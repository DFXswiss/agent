// U-WEB-ui-tasks (landing, rule E-70, ADR-796): the landing page of the tasks (`/o/:org/tasks`) in jsdom against the
// core test world – the heading, "Capture task" as the way to the capture form of the full list, the summary of the
// hub's counters with a link per figure, the first ten rows with "Show all {n}", the one quiet control (the situation,
// kept in the address) with the first entries of that situation, the empty state, and the addresses of the full list
// (`?view=`, `?group=`) that open there.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setLog } from '../../src/core/store/slices/orgs';
import { I18nProvider } from '../../src/ui/i18n';
import { TasksLandingScreen } from '../../src/ui/screens/tasks/TasksLandingScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { record as attention } from '../core/attention/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

function mount(t: TaskWorld, query = '', locale: 'en' | 'de' = 'en') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/tasks', element: <TasksLandingScreen /> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [`/o/${t.org}/tasks${query}`] },
  );
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

function event(t: TaskWorld, scope: string, seq: number, header: Record<string, unknown>, body: unknown): EventEntry {
  return {
    org: t.org,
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

const at = (minute: number) => `2026-11-21T12:${String(minute).padStart(2, '0')}:00.000Z`;
const id = (n: number) => `task-${String(n).padStart(2, '0')}`;

const COUNTS = {
  by_status: { todo: 7, inProgress: 4, completed: 1234 },
  by_urgency: { low: 0, normal: 9, high: 1, urgent: 2 },
  by_situation: { answer: 0, person: 0, merge: 0, decision: 0, stuck: 0, paused: 0, result: 0, todo: 7, working: 4 },
  total: 1245,
};

/** Ada's organization with `count` tasks in the default workgroup (task 0 the newest), named "Task 00" and on. */
async function world(count: number, counts: unknown = COUNTS) {
  const t = await taskWorld();
  putEvents(t.store, t.org, [
    event(t, t.org, 1, { kind: 'wg.profile', wg: t.wg, author: t.me.id }, { name: 'Default' }),
    event(t, t.org, 2, { kind: 'member.profile', ref: t.me.id, author: t.me.id }, { display_name: 'Ada' }),
  ]);
  putEvents(
    t.store,
    t.wg,
    Array.from({ length: count }, (_, index) =>
      event(
        t,
        t.wg,
        index + 1,
        { kind: 'task.meta', task: id(index), author: t.me.id },
        { title: `Task ${String(index).padStart(2, '0')}` },
      ),
    ),
  );
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
    tasks: Array.from({ length: count }, (_, index) =>
      taskRow(t, { task_id: id(index), last_activity_at: at(59 - index) }),
    ),
    next_before: null,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => counts);
  for (const scope of [t.org, t.wg]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  }
  return t;
}

const titles = () => screen.queryAllByTestId('tasks.row.title').map((node) => node.textContent);
const situationSelect = () =>
  document.querySelector<HTMLSelectElement>('[data-testid="tasks.bar.select"][data-key="situation"]')!;
const figure = (name: string) => screen.getByTestId(`tasks.summary.link.${name}`);

describe('the landing page of the tasks', () => {
  it('shows the summary, the first ten rows and the way to the full list', async () => {
    const t = await world(12);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(10));
    expect(screen.getByTestId('tasks.landing.title')).toHaveTextContent(/^Tasks$/);
    // the ten tasks with the newest activity, one row each with the workgroup; no window, no paging, no search status
    expect(titles()).toEqual(Array.from({ length: 10 }, (_, index) => `Task ${String(index).padStart(2, '0')}`));
    expect(screen.getByTestId('tasks.list')).toHaveAttribute('aria-label', 'Tasks');
    expect(screen.getAllByTestId('tasks.row')).toHaveLength(10);
    expect(screen.getAllByTestId('tasks.row')[0]).toHaveAttribute('data-task', id(0));
    expect(screen.getAllByTestId('tasks.row.wg')[0]).toHaveTextContent('Default');
    expect(screen.getAllByTestId('tasks.row.owner')[0]).toHaveTextContent('Ada');
    expect(screen.queryByTestId('tasks.more')).toBeNull();
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
    expect(screen.queryByTestId('tasks.search.status')).toBeNull();
    expect(screen.queryByTestId('tasks.empty')).toBeNull();
    // the hub's figures (rule E-58), each a link to the full list with that filter set
    await waitFor(() => expect(figure('total')).toHaveTextContent(/^1,245$/));
    const all = `/o/${t.org}/tasks/all`;
    expect(
      ['total', 'todo', 'inProgress', 'completed', 'urgent'].map((name) => [
        screen.getByTestId(`tasks.summary.figure.${name}`).querySelector('dt')?.textContent,
        figure(name).textContent,
        figure(name).getAttribute('href'),
      ]),
    ).toEqual([
      ['All tasks', '1,245', all],
      ['To do', '7', `${all}?status=todo`],
      ['Begun', '4', `${all}?status=inProgress`],
      ['Completed', '1,234', `${all}?status=completed`],
      ['Urgent', '2', `${all}?urgency=urgent`],
    ]);
    expect(t.client.calls.filter((call) => call.target.includes('/tasks/counts')).map((call) => call.target)).toContain(
      `/v1/orgs/${t.org}/tasks/counts`,
    );
    // "Show all {n}" names the hub's number and leads to the full list
    expect(screen.getByTestId('tasks.summary.show-all')).toHaveTextContent('Show all 1,245');
    expect(screen.getByTestId('tasks.summary.show-all')).toHaveAttribute('href', all);
    expect(screen.getByTestId('tasks.summary.show-all')).toHaveAttribute('data-total', '1245');
    expect(screen.queryByTestId('tasks.summary.remainder')).toBeNull();
    expect(screen.queryByTestId('tasks.summary.error')).toBeNull();
    // "Capture task" leads to the capture form of the full list
    expect(screen.getByTestId('tasks.landing.capture')).toHaveTextContent('Capture task');
    expect(screen.getByTestId('tasks.landing.capture')).toHaveAttribute('href', `${all}?capture=1`);
    // one quiet control: the situation, nothing chosen
    expect(screen.getAllByTestId('tasks.bar.select')).toHaveLength(1);
    expect(situationSelect()).toHaveValue('');
    expect(
      within(situationSelect())
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['All', 'Waiting for me', 'Stuck', 'Running', 'Finished today']);
    expect(screen.queryByTestId('tasks.bar.search')).toBeNull();
    expect(screen.queryByTestId('tasks.bar.reset')).toBeNull();
    // nothing of the full list stands here
    for (const absent of ['tasks.mode', 'calm.filter.more', 'tasks.views', 'tickets.capture', 'attention.overview']) {
      expect(screen.queryByTestId(absent)).toBeNull();
    }
  });

  it('waits for the verified log and the user, and shows dashes until the counters arrive', async () => {
    const t = await world(2, new Promise(() => undefined));
    const log = t.world.log!;
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    mount(t);
    expect(screen.getByTestId('tasks.loading')).toHaveTextContent('Loading');
    expect(screen.queryByTestId('tasks.landing')).toBeNull();
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    act(() => setLog(t.store, t.org, log));
    expect(screen.getByTestId('tasks.loading')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    await waitFor(() => expect(titles()).toEqual(['Task 00', 'Task 01']));
    for (const name of ['total', 'todo', 'inProgress', 'completed', 'urgent']) {
      expect(figure(name)).toHaveTextContent(/^–$/);
    }
    // no number yet: no "Show all {n}" that would name a wrong one, but the plain way to the full list
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveTextContent(/^Show all tasks$/);
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveAttribute('href', `/o/${t.org}/tasks/all`);
    // not read is not failed
    expect(screen.queryByTestId('tasks.summary.error')).toBeNull();
  });

  it('says when the counters could not be read, shows dashes and keeps the plain way to the full list', async () => {
    const t = await world(12);
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return COUNTS;
    });
    mount(t);
    expect(await screen.findByTestId('tasks.summary.error')).toHaveTextContent('The counts could not be loaded.');
    expect(screen.getByTestId('tasks.summary.error')).toHaveAttribute('role', 'alert');
    for (const name of ['total', 'todo', 'inProgress', 'completed', 'urgent']) {
      expect(figure(name)).toHaveTextContent(/^–$/);
    }
    // the rows are read on their own; the way on names no number of the browser's own (rule E-58)
    await waitFor(() => expect(titles()).toHaveLength(10));
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveTextContent(/^Show all tasks$/);
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveAttribute('href', `/o/${t.org}/tasks/all`);
    // read again after a reconnect: the figures, "Show all {n}" instead of the plain link, no failure any more
    fail = false;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(figure('total')).toHaveTextContent(/^1,245$/));
    expect(screen.queryByTestId('tasks.summary.error')).toBeNull();
    expect(screen.queryByTestId('tasks.summary.remainder')).toBeNull();
    expect(screen.getByTestId('tasks.summary.show-all')).toHaveTextContent('Show all 1,245');
  });

  it('explains how to create a task when there is none, in German too', async () => {
    const t = await world(0, {
      by_status: { todo: 0, inProgress: 0, completed: 0 },
      by_urgency: { low: 0, normal: 0, high: 0, urgent: 0 },
      by_situation: { ...COUNTS.by_situation, todo: 0, working: 0 },
      total: 0,
    });
    const router = mount(t, '', 'de');
    const empty = await screen.findByTestId('tasks.empty');
    expect(empty).toHaveTextContent('Es gibt noch keine Tasks.');
    expect(empty).toHaveTextContent('Öffne „Start“');
    expect(screen.getByTestId('tasks.landing.title')).toHaveTextContent(/^Tasks$/);
    expect(screen.getByTestId('tasks.landing.capture')).toHaveTextContent('Task erfassen');
    expect(screen.queryByTestId('tasks.list')).toBeNull();
    await waitFor(() => expect(figure('total')).toHaveTextContent(/^0$/));
    // counted, and not more than the rows shown: no "Show all {n}", but the plain way to the full list, which holds
    // the search, the filters and the views
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveTextContent(/^Alle Tasks anzeigen$/);
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveAttribute('href', `/o/${t.org}/tasks/all`);
    expect(within(situationSelect()).getAllByRole('option')[1]).toHaveTextContent('Wartet auf mich');
    fireEvent.click(screen.getByTestId('tasks.overview.create'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}`));
  });

  it('offers no capture to a person who can write no workgroup', async () => {
    // Bob was removed from Ada's organization: its log is verified, but he writes (and reads) no workgroup of it
    const t = await taskWorld({ member: true });
    await t.world.batch(t.ada, [{ type: 'remove', subject: t.me.id }]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => COUNTS);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t);
    expect(await screen.findByTestId('tasks.landing.title')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.landing.capture')).toBeNull();
    expect(t.client.calls.some((call) => call.target.startsWith(`/v1/workgroups/${t.wg}/tasks`))).toBe(false);
  });

  it('shows the first entries of a situation, kept in the address, and returns to all tasks', async () => {
    const t = await world(3);
    const asked: URLSearchParams[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
      const params = new URLSearchParams(target.split('?')[1]);
      asked.push(params);
      return params.get('category') === 'needs_decision'
        ? {
            items: [{ task: taskRow(t, { task_id: id(0) }), attention: attention(id(0), { waits_for: t.me.id }) }],
            next_before: null,
          }
        : { items: [], next_before: params.get('category') === 'blocked' ? 'older' : null };
    });
    const router = mount(t, '?situation=mine');
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(screen.getByTestId('attention.group.needs_decision')).toHaveTextContent('Waiting for me');
    expect(within(screen.getByTestId('attention.item')).getByTestId('tasks.row.title')).toHaveTextContent('Task 00');
    expect(asked[0]!.get('mine')).toBe('1');
    expect(situationSelect()).toHaveValue('mine');
    // the list of all tasks and its "Show all" give way to the situation's own overview
    expect(screen.queryByTestId('tasks.table')).toBeNull();
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    expect(screen.queryByTestId('tasks.summary.remainder')).toBeNull();
    expect(screen.getByTestId('attention.overview')).toBeInTheDocument();
    // one entry: nothing more to show, so no link
    expect(screen.queryByTestId('attention.overview.show-all')).toBeNull();
    // the summary stays
    await waitFor(() => expect(figure('total')).toHaveTextContent('1,245'));
    // the chip names the situation; another choice replaces it in the address
    expect(screen.getByTestId('tasks.bar.chip')).toHaveTextContent('Situation: Waiting for me');
    fireEvent.change(situationSelect(), { target: { value: 'done' } });
    expect(await screen.findByTestId('attention.empty')).toHaveTextContent('Nothing finished today.');
    expect(router.state.location.search).toBe('?situation=done');
    expect(asked.at(-1)!.get('situation')).toBe('closed');
    // a situation the hub has more of than it delivered, without a number: the way on names none
    fireEvent.change(situationSelect(), { target: { value: 'blocked' } });
    await waitFor(() => expect(router.state.location.search).toBe('?situation=blocked'));
    const further = await screen.findByTestId('attention.overview.remainder');
    expect(further).toHaveAttribute('href', `/o/${t.org}/tasks/all?situation=blocked`);
    // "Reset" returns to all tasks and leaves the address without a situation
    fireEvent.click(screen.getByTestId('tasks.bar.reset'));
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(router.state.location.search).toBe('');
    expect(situationSelect()).toHaveValue('');
    expect(screen.queryByTestId('attention.overview')).toBeNull();
    // chosen and cleared by the select as well
    fireEvent.change(situationSelect(), { target: { value: 'working' } });
    expect(await screen.findByTestId('attention.group.working')).toHaveTextContent('Running');
    expect(router.state.location.search).toBe('?situation=working');
    fireEvent.change(situationSelect(), { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(router.state.location.search).toBe('');
  });

  it('names the number of the chosen situation the hub counted in this organization', async () => {
    const t = await world(12);
    // the hub's counters of the route's organization (rule E-58): more than the entries it delivered with the page
    const summary = {
      needs_decision: 40,
      needs_decision_mine: 37,
      blocked: 21,
      working: 15,
      done_since: 9,
      open_working: 15,
      open_waiting: 40,
      open_no_agent: 21,
      closed_since: 4,
      open_answer: 40,
      open_person: 0,
      open_merge: 0,
      open_decision: 0,
      open_stuck: 21,
      open_paused: 0,
      open_result: 0,
      open_todo: 0,
      open_total: 76,
    };
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => summary);
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => ({
      items:
        new URLSearchParams(target.split('?')[1]).get('category') === 'closed'
          ? []
          : Array.from({ length: 12 }, (_, index) => ({
              task: taskRow(t, { task_id: id(index) }),
              attention: attention(id(index), { waits_for: t.me.id, since: at(59 - index) }),
            })),
      next_before: 'older',
    }));
    mount(t, '?situation=mine');
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(10));
    const all = () => screen.getByTestId('attention.overview.show-all');
    await waitFor(() => expect(all()).toHaveTextContent('Show all 37'));
    expect(all()).toHaveAttribute('href', `/o/${t.org}/tasks/all?situation=mine`);
    expect(all()).toHaveAttribute('data-total', '37');
    expect(screen.queryByTestId('attention.overview.remainder')).toBeNull();
    // each situation names its own counter of the summary
    fireEvent.change(situationSelect(), { target: { value: 'blocked' } });
    await waitFor(() => expect(all()).toHaveTextContent('Show all 21'));
    fireEvent.change(situationSelect(), { target: { value: 'working' } });
    await waitFor(() => expect(all()).toHaveTextContent('Show all 15'));
    // "Finished today": four tasks, none more than the page shows, so no link
    fireEvent.change(situationSelect(), { target: { value: 'done' } });
    expect(await screen.findByTestId('attention.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('attention.overview.show-all')).toBeNull();
    // the numbers were read from the summary of the route's organization
    expect(t.client.of(`GET /v1/orgs/${t.org}/attention/summary`).length).toBeGreaterThan(0);
  });

  it('ignores an unknown situation in the address', async () => {
    const t = await world(1);
    mount(t, '?situation=later');
    await waitFor(() => expect(titles()).toEqual(['Task 00']));
    expect(screen.queryByTestId('attention.overview')).toBeNull();
    expect(t.client.calls.some((call) => call.target.includes('/attention'))).toBe(false);
  });

  it('opens the full list for an address that names a saved view, the grouping by person or "My tasks"', async () => {
    const t = await world(1);
    const view = mount(t, '?view=0190f000-0000-7000-8000-0000000000d7&filters=1');
    await waitFor(() => expect(view.state.location.pathname).toBe(`/o/${t.org}/tasks/all`));
    expect(view.state.location.search).toBe('?view=0190f000-0000-7000-8000-0000000000d7&filters=1');
    expect(screen.getByTestId('elsewhere')).toBeInTheDocument();
    expect(view.state.historyAction).toBe('REPLACE');
    const grouped = mount(t, '?group=person');
    await waitFor(() => expect(grouped.state.location.pathname).toBe(`/o/${t.org}/tasks/all`));
    expect(grouped.state.location.search).toBe('?group=person');
    // "My tasks" of a link of before the full list had its own address
    const mine = mount(t, '?mine=1');
    await waitFor(() => expect(mine.state.location.pathname).toBe(`/o/${t.org}/tasks/all`));
    expect(mine.state.location.search).toBe('?mine=1');
  });
});
