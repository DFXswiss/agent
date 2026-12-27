// U-WEB-work-backlog (ADR-906 sections 4 and 10; WM-21): the backlog and the sprints of a topic - the sprints the hub
// answers with their counts and estimates in the board's unit and their first tasks, the backlog proper, the names of a
// sprint (its number without a sealed one), planning a task into a sprint or the backlog with the shared drag and drop
// (one write of its fields, the pending mark, the backlog read again, a refusal in words), creating, starting,
// completing and archiving a sprint with what the hub moved said in words, the full list of a part, a board without
// sprints, and on the board the sprint choice and the sprint's health. With the switch off the backlog is no view.
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, Outlet, RouterProvider, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { putTypes } from '../../../src/core/store/slices/work';
import { formatDay } from '../../../src/core/work/days';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { I18nProvider } from '../../../src/ui/i18n';
import { BacklogPartScreen } from '../../../src/ui/screens/backlog/BacklogPartScreen';
import { BacklogScreen } from '../../../src/ui/screens/backlog/BacklogScreen';
import { useOpenSprints } from '../../../src/ui/screens/backlog/parts';
import { BoardScreen } from '../../../src/ui/screens/board/BoardScreen';
import type { TopicViewContext } from '../../../src/ui/screens/topics/context';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { servedViews, topicViews } from '../../../src/ui/work/topicViews';
import { putSealed, sealed, TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { held, named } from '../task-page/kit';
import { task } from './timeline-kit';
import { workWorld, type WorkWorld } from './world';
import { explained } from '../explained';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const BOARD = '0190f000-0000-7000-8000-00000000b001';
const COLUMN = '0190f000-0000-7000-8000-00000000b101';
const S1 = '0190f000-0000-7000-8000-00000000c001';
const S2 = '0190f000-0000-7000-8000-00000000c002';
const A = '0190f000-0000-7000-8000-0000000000a1';
const B = '0190f000-0000-7000-8000-0000000000a2';
const C = '0190f000-0000-7000-8000-0000000000a3';

interface Part {
  ids: string[];
  count?: number;
}

interface BacklogWorld {
  readonly t: WorkWorld;
  readonly rows: Record<string, TaskRow>;
  mode: 'scrum' | 'kanban';
  parts: Record<string, Part>;
  sprints: { id: string; number: number; state: 'planned' | 'active' }[];
}

function boardBody(w: BacklogWorld): Record<string, unknown> {
  return {
    board_id: BOARD,
    topic_id: TOPIC,
    computed: false,
    mode: w.mode,
    swimlane: 'none',
    position: 1,
    version: 2,
    archived_at: null,
    estimate_unit: 'points',
    columns: [{ column_id: COLUMN, statuses: ['todo'], wip_max: null, archived_at: null }],
    unmapped: [],
  };
}

function sprintBody(id: string, number: number, state: string): Record<string, unknown> {
  return {
    sprint_id: id,
    board_id: BOARD,
    number,
    state,
    start_date: state === 'planned' ? null : '2026-12-21',
    end_date: state === 'planned' ? null : '2027-01-03',
    started_at: null,
    started_by: null,
    completed_at: null,
    completed_by: null,
    created_at: null,
    created_by: null,
    archived_at: null,
    archived_by: null,
  };
}

const rowOf = (w: BacklogWorld, id: string) => w.t.store.getState().tasks.tasks[id] ?? w.rows[id]!;

function backlogAnswer(w: BacklogWorld): Record<string, unknown> {
  const part = (key: string) => w.parts[key] ?? { ids: [] };
  return {
    board: boardBody(w),
    sprints:
      w.mode === 'scrum'
        ? w.sprints.map((item) => ({
            sprint: sprintBody(item.id, item.number, item.state),
            count: part(item.id).count ?? part(item.id).ids.length,
            estimate: part(item.id).ids.length * 3,
            tasks: part(item.id)
              .ids.slice(0, 5)
              .map((id) => rowOf(w, id)),
          }))
        : [],
    backlog: {
      count: part('backlog').count ?? part('backlog').ids.length,
      estimate: part('backlog').ids.length * 3,
      more: false,
      tasks: part('backlog')
        .ids.slice(0, 10)
        .map((id) => rowOf(w, id)),
    },
    sprints_planned: w.sprints.filter((item) => item.state === 'planned').length,
    readers: [],
  };
}

async function backlogWorld(): Promise<BacklogWorld> {
  const t = await workWorld(true);
  named(t);
  const key = (number: number) => ({ number, key: { topic_id: TOPIC, number } });
  const rows: Record<string, TaskRow> = {
    [A]: task(t, A, { issue_type: 'story', status: 'todo', points: 5, ...key(31) } as never, 'Card form'),
    [B]: task(t, B, { issue_type: 'story', status: 'todo', ...key(32) }, 'Receipt'),
    [C]: task(t, C, { issue_type: 'bug', status: 'todo', ...key(33) }, 'Refund'),
  };
  const w: BacklogWorld = {
    t,
    rows,
    mode: 'scrum',
    parts: { [S1]: { ids: [A] }, [S2]: { ids: [] }, backlog: { ids: [B, C] } },
    sprints: [
      { id: S1, number: 1, state: 'active' },
      { id: S2, number: 2, state: 'planned' },
    ],
  };
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({ boards: [boardBody(w)], live: 1, archived: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/boards/${BOARD}/backlog`, () => backlogAnswer(w));
  t.client.on(`GET /v1/orgs/${t.org}/boards/${BOARD}/sprints`, (_body, target) => {
    const state = new URLSearchParams(target.split('?')[1]).get('state');
    const sprints = w.sprints.filter((item) => item.state === state);
    return {
      sprints: sprints.map((item) => sprintBody(item.id, item.number, item.state)),
      next_before: null,
      total: sprints.length,
    };
  });
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return w;
}

function Shell() {
  const location = useLocation();
  const [, , org = '', , topic = ''] = location.pathname.split('/');
  const context: TopicViewContext = { org, topic, name: 'Payments', prefix: 'SEC' };
  return (
    <>
      <output hidden data-testid="backlog.address">
        {location.pathname}
        {location.search}
      </output>
      <Outlet context={context} />
    </>
  );
}

function mount(t: WorkWorld, rest = '/backlog', locale: Locale = 'en') {
  const router = createMemoryRouter(
    [
      {
        path: '/o/:org/topics/:topic',
        element: <Shell />,
        children: [
          { path: 'board', element: <BoardScreen /> },
          { path: 'backlog', element: <BacklogScreen /> },
          { path: 'backlog/sprints/:sprint', element: <BacklogPartScreen /> },
          { path: 'backlog/tasks', element: <BacklogPartScreen /> },
        ],
      },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
    ],
    { initialEntries: [`/o/${t.org}/topics/${TOPIC}${rest}`] },
  );
  render(
    <I18nProvider value={createI18n(locale)}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <RouterProvider router={router} />
      </AppEnvProvider>
    </I18nProvider>,
  );
  return router;
}

async function opened(w: BacklogWorld, locale: Locale = 'en') {
  mount(w.t, '/backlog', locale);
  await waitFor(() => expect(screen.getByTestId('backlog.body')).toHaveAttribute('data-read', 'true'));
}

const BACKLOG = (w: BacklogWorld) => `GET /v1/orgs/${w.t.org}/boards/${BOARD}/backlog`;
const part = (id: string) => screen.getAllByTestId('backlog.part').find((item) => item.dataset.part === id)!;
const tasks = (id: string) =>
  within(part(id))
    .queryAllByTestId('backlog.task')
    .map((item) => item.dataset.task);
const item = (id: string) => screen.getAllByTestId('backlog.task').find((entry) => entry.dataset.task === id)!;

describe('the backlog of a topic', () => {
  it('shows the sprints by number with their state, days, counts and estimates, then the backlog proper', async () => {
    const w = await backlogWorld();
    await opened(w);
    expect(screen.getByTestId('backlog.head')).toHaveTextContent('Backlog of Unnamed board of Payments');
    expect(screen.getAllByTestId('backlog.part').map((entry) => entry.dataset.part)).toEqual([S1, S2, 'backlog']);
    expect(within(part(S1)).getByTestId('backlog.sprint.name')).toHaveTextContent('Sprint 1');
    expect(within(part(S1)).getByTestId('backlog.sprint.state')).toHaveTextContent('Active');
    // the days by the language through Intl, as the dates section and the timeline show them (06-web.md §12.3c)
    expect(within(part(S1)).getByTestId('backlog.sprint.days')).toHaveTextContent('Dec 21, 2026 to Jan 3, 2027');
    expect(within(part(S1)).getByTestId('backlog.part.figures')).toHaveTextContent('1 task, 3 story points');
    expect(within(part(S2)).getByTestId('backlog.sprint.days')).toHaveTextContent('No days set');
    expect(tasks(S1)).toEqual([A]);
    expect(tasks('backlog')).toEqual([B, C]);
    expect(within(part('backlog')).getByTestId('backlog.part.figures')).toHaveTextContent('2 tasks, 6 story points');
    expect(within(item(A)).getByTestId('backlog.task.points')).toHaveTextContent('5 story points');
    expect(within(item(A)).getByTestId('backlog.task.link')).toHaveAttribute('href', `/o/${w.t.org}/t/${A}`);
    // the active sprint stands open, a planned one closed until asked for (C6)
    expect(within(part(S1)).getByTestId('backlog.sprint.toggle')).toHaveAttribute('aria-expanded', 'true');
    const toggle = within(part(S2)).getByTestId('backlog.sprint.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
  });

  it('shows the first sprint, one further sprint by its choice and the first three tasks of a sprint (C2)', async () => {
    const w = await backlogWorld();
    const [D, E] = ['0190f000-0000-7000-8000-0000000000a4', '0190f000-0000-7000-8000-0000000000a5'];
    w.rows[D] = task(w.t, D, { issue_type: 'task', status: 'todo' }, 'Payout');
    w.rows[E] = task(w.t, E, { issue_type: 'task', status: 'todo' }, 'Ledger');
    const further = [3, 4, 5].map((number) => `0190f000-0000-7000-8000-00000000c00${number}`);
    const [, S4, S5] = further as [string, string, string];
    w.sprints = [
      { id: S1, number: 1, state: 'active' },
      { id: S2, number: 2, state: 'planned' },
      ...further.map((id, at) => ({ id, number: at + 3, state: 'planned' as const })),
    ];
    w.parts[S1] = { ids: [A, B, C, D, E], count: 6 };
    w.parts.backlog = { ids: [] };
    await opened(w);
    // the first sprint and one further sprint, never all twenty headings; the first three tasks of a sprint
    expect(screen.getAllByTestId('backlog.part').map((entry) => entry.dataset.part)).toEqual([S1, S2, 'backlog']);
    expect(tasks(S1)).toEqual([A, B, C]);
    expect(within(part(S1)).getByTestId('backlog.part.all')).toHaveTextContent('Show all 6');
    const choice = screen.getByTestId('backlog.further.choice');
    expect(choice).toHaveAccessibleName('Further sprints (4)');
    expect(
      within(choice)
        .getAllByRole('option')
        .map((entry) => entry.textContent),
    ).toEqual(['Sprint 2 (Planned)', 'Sprint 3 (Planned)', 'Sprint 4 (Planned)', 'Sprint 5 (Planned)']);
    expect(choice).toHaveValue(S2);
    // another one chosen: it shows open, with its acts
    fireEvent.change(choice, { target: { value: S4 } });
    expect(screen.getAllByTestId('backlog.part').map((entry) => entry.dataset.part)).toEqual([S1, S4, 'backlog']);
    expect(within(part(S4)).getByTestId('backlog.sprint.toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(within(part(S4)).getByTestId('backlog.sprint.archive')).toBeInTheDocument();
    // a task moved into a sprint the page does not show: that sprint shows, with the task at its drop place
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => {
      w.parts[S1] = { ids: [B, C, D, E], count: 5 };
      w.parts[S5] = { ids: [A] };
      return { task: w.rows[A] };
    });
    fireEvent.click(within(item(A)).getByTestId('backlog.task.menu'));
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === S5)!,
    );
    await waitFor(() => expect(tasks(S5)).toEqual([A]));
    expect(screen.getByTestId('backlog.further.choice')).toHaveValue(S5);
    expect(tasks(S1)).toEqual([B, C, D]);
  });

  it("leads to a part's full list where it holds more than it shows, and the list reads it page by page", async () => {
    const w = await backlogWorld();
    w.parts[S1] = { ids: [A], count: 7 };
    await opened(w);
    const all = within(part(S1)).getByTestId('backlog.part.all');
    expect(all).toHaveTextContent('Show all 7');
    expect(all).toHaveAttribute('href', `/o/${w.t.org}/topics/${TOPIC}/backlog/sprints/${S1}`);
    const path = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/backlog/tasks`;
    w.t.client.on(path, () => ({
      tasks: [w.rows[A]],
      readers: [],
      next_cursor: null,
      total: 7,
      estimate: 21,
      more: false,
    }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/sprints/${S1}`, () => ({ sprint: sprintBody(S1, 1, 'active') }));
    fireEvent.click(all);
    await screen.findByTestId('backlog.page');
    await waitFor(() =>
      expect(screen.getAllByTestId('backlog.page.item').map((entry) => entry.dataset.task)).toEqual([A]),
    );
    expect(new URLSearchParams(w.t.client.of(path)[0]!.target.split('?')[1]).get('sprint')).toBe(S1);
    expect(screen.getByTestId('backlog.page.back')).toHaveAttribute('href', `/o/${w.t.org}/topics/${TOPIC}/backlog`);
  });

  it('plans a task into a sprint with one write of its fields and reads the backlog again', async () => {
    const w = await backlogWorld();
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => {
      w.parts.backlog = { ids: [C] };
      w.parts[S2] = { ids: [B] };
      return { task: w.rows[B] };
    });
    await opened(w);
    const reads = w.t.client.of(BACKLOG(w)).length;
    fireEvent.click(within(item(B)).getByTestId('backlog.task.menu'));
    // the button stands at the right end of the task's line: the menu opens towards the page, not past its edge
    expect(screen.getByTestId('backlog.task.menu.list')).toHaveClass('right-0');
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === S2)!,
    );
    await waitFor(() => expect(w.t.client.of(`PUT /v1/tasks/${B}/fields`)).toHaveLength(1));
    expect(w.t.client.of(`PUT /v1/tasks/${B}/fields`)[0]!.body).toMatchObject({ sprint_id: S2 });
    await waitFor(() => expect(w.t.client.of(BACKLOG(w)).length).toBe(reads + 1));
    await waitFor(() => expect(tasks(S2)).toEqual([B]));
    expect(tasks('backlog')).toEqual([C]);
    // the hub's answer said with the names of the task and of the sprint, never their IDs
    const live = screen.getByTestId('backlog.live');
    await waitFor(() => expect(live).toHaveTextContent(/ is now in /));
    expect(live).not.toHaveTextContent(B);
    expect(live).not.toHaveTextContent(S2);
  });

  it('says a full sprint in words beside the task at its old place', async () => {
    const w = await backlogWorld();
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => {
      throw new HubError('quota_exceeded', 413, { quota: { scope: 'sprint', limit: 50, used: 50 } });
    });
    await opened(w);
    fireEvent.click(within(item(B)).getByTestId('backlog.task.menu'));
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === S1)!,
    );
    const refused = await screen.findByTestId('backlog.task.refused');
    expect(item(B)).toContainElement(refused);
    expect(refused).toHaveTextContent(/at most 50 tasks/);
    expect(refused).not.toHaveTextContent(B);
    expect(refused).not.toHaveTextContent(S1);
    expect(tasks('backlog')).toEqual([B, C]);
  });

  it('says a sprint that no longer takes tasks in its own words, and reads the backlog again', async () => {
    const w = await backlogWorld();
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => {
      // the sprint was completed or archived meanwhile: the hub answers as for a sub-task that follows its parent
      throw new HubError('request_invalid', 400, { pointers: ['/sprint_id'] });
    });
    await opened(w);
    const reads = w.t.client.of(BACKLOG(w)).length;
    fireEvent.click(within(item(B)).getByTestId('backlog.task.menu'));
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === S2)!,
    );
    const refused = await screen.findByTestId('backlog.task.refused');
    expect(refused).toHaveTextContent(/no longer takes tasks/);
    expect(refused).not.toHaveTextContent(/sub-task/);
    await waitFor(() => expect(w.t.client.of(BACKLOG(w)).length).toBe(reads + 1));
  });

  it('names a sprint that no longer takes tasks by its name, also when the backlog read again no longer holds it', async () => {
    const w = await backlogWorld();
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => {
      // the sprint was archived meanwhile: the backlog read again no longer shows it
      w.sprints = w.sprints.filter((entry) => entry.id !== S2);
      throw new HubError('request_invalid', 400, { pointers: ['/sprint_id'] });
    });
    await opened(w);
    fireEvent.click(within(item(B)).getByTestId('backlog.task.menu'));
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === S2)!,
    );
    await screen.findByTestId('backlog.task.refused');
    await waitFor(() =>
      expect(screen.getAllByTestId('backlog.part').map((entry) => entry.dataset.part)).toEqual([S1, 'backlog']),
    );
    const refused = screen.getByTestId('backlog.task.refused');
    expect(refused).toHaveTextContent('Sprint 2 no longer takes tasks');
    expect(refused).not.toHaveTextContent(S2);
  });

  it('says that a sub-task stays in the sprint of its parent', async () => {
    const w = await backlogWorld();
    const parent = '0190f000-0000-7000-8000-0000000000af';
    w.rows[C] = task(w.t, C, { issue_type: 'subtask', parent_id: parent, status: 'todo' } as never, 'Refund');
    w.t.client.on(`PUT /v1/tasks/${C}/fields`, () => {
      throw new HubError('request_invalid', 400, { pointers: ['/sprint_id'] });
    });
    await opened(w);
    fireEvent.click(within(item(C)).getByTestId('backlog.task.menu'));
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === S2)!,
    );
    expect(await screen.findByTestId('backlog.task.refused')).toHaveTextContent(/stays in the sprint of its parent/);
  });

  it('moves a task up and down in its part by its rank', async () => {
    const w = await backlogWorld();
    w.t.client.on('POST /v1/tasks/rank', () => ({ tasks: [w.rows[B]] }));
    await opened(w);
    expect(within(item(B)).getByTestId('backlog.task.up')).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(within(item(B)).getByTestId('backlog.task.down'));
    await waitFor(() => expect(w.t.client.of('POST /v1/tasks/rank')).toHaveLength(1));
    expect(w.t.client.of('POST /v1/tasks/rank')[0]!.body).toEqual({ task_ids: [B], after_task_id: C });
  });
});

describe('the acts on a sprint', () => {
  it('creates a sprint under an ID of the client and says so', async () => {
    const w = await backlogWorld();
    await opened(w);
    fireEvent.click(screen.getByTestId('backlog.create'));
    const dialog = await screen.findByTestId('backlog.create.dialog');
    // the ID the dialog chose once (its fields are named after it)
    const id = within(dialog)
      .getByTestId('backlog.create.name')
      .id.replace(/-name$/, '');
    expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-7/);
    w.t.client.on(`PUT /v1/orgs/${w.t.org}/sprints/${id}`, () => {
      w.sprints = [...w.sprints, { id, number: 3, state: 'planned' }];
      return { sprint: sprintBody(id, 3, 'planned') };
    });
    fireEvent.click(within(dialog).getByTestId('backlog.create.dialog.save'));
    await waitFor(() => expect(screen.getByTestId('backlog.done')).toHaveTextContent('Sprint 3 was created.'));
    const calls = w.t.client.of(`PUT /v1/orgs/${w.t.org}/sprints/${id}`);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.body).toEqual({ board_id: BOARD });
    // the new sprint is a further one: offered in the choice, the page still shows two sprints
    await waitFor(() =>
      expect(
        within(screen.getByTestId('backlog.further.choice'))
          .getAllByRole('option')
          .map((entry) => entry.textContent),
      ).toEqual(['Sprint 2 (Planned)', 'Sprint 3 (Planned)']),
    );
    expect(screen.getAllByTestId('backlog.part')).toHaveLength(3);
  });

  it('refuses a goal without a name, and a name of more than one line, before it sends anything', async () => {
    const w = await backlogWorld();
    await opened(w);
    fireEvent.click(screen.getByTestId('backlog.create'));
    const dialog = await screen.findByTestId('backlog.create.dialog');
    expect(explained('backlog.create.name.info')).toBe('Without a name the sprint is named by its number.');
    fireEvent.change(within(dialog).getByTestId('backlog.create.goal'), { target: { value: 'Ship refunds' } });
    fireEvent.click(within(dialog).getByTestId('backlog.create.dialog.save'));
    expect(within(dialog).getByTestId('backlog.dialog.problem')).toHaveTextContent('A goal needs a name as well.');
    expect(w.t.client.calls.filter((call) => call.method === 'PUT')).toHaveLength(0);
  });

  it('starts a planned sprint with its days, refusing days the hub would refuse', async () => {
    const w = await backlogWorld();
    w.sprints = [{ id: S2, number: 2, state: 'planned' }];
    w.t.client.on(`POST /v1/orgs/${w.t.org}/sprints/${S2}/start`, () => ({ sprint: sprintBody(S2, 2, 'active') }));
    await opened(w);
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.start'));
    const dialog = await screen.findByTestId('backlog.start.dialog');
    // the hub's days are UTC days, and the (i) of the first day says so
    const utc = explained('backlog.start.utc');
    expect(utc).toContain('UTC days');
    // with the UTC day of today by the language, never raw
    const today = new Date(w.t.app.tasks.now()).toISOString().slice(0, 10);
    expect(utc).toContain(`today is ${formatDay(today, 'en')} in UTC`);
    expect(utc).not.toMatch(/\d{4}-\d{2}-\d{2}/);
    fireEvent.change(within(dialog).getByTestId('backlog.start.first'), { target: { value: '2027-01-10' } });
    fireEvent.change(within(dialog).getByTestId('backlog.start.last'), { target: { value: '2027-01-09' } });
    fireEvent.click(within(dialog).getByTestId('backlog.start.dialog.save'));
    expect(within(dialog).getByTestId('backlog.dialog.problem')).toHaveTextContent('cannot be before');
    fireEvent.change(within(dialog).getByTestId('backlog.start.last'), { target: { value: '2027-01-23' } });
    fireEvent.click(within(dialog).getByTestId('backlog.start.dialog.save'));
    await waitFor(() => expect(screen.getByTestId('backlog.done')).toHaveTextContent('Sprint 2 was started.'));
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/sprints/${S2}/start`)[0]!.body).toEqual({
      start_date: '2027-01-10',
      end_date: '2027-01-23',
    });
  });

  it('keeps "Start sprint" off while the board has an active sprint, and says why in a visible sentence', async () => {
    const w = await backlogWorld();
    await opened(w);
    const start = within(part(S2)).getByTestId('backlog.sprint.start');
    expect(start).toHaveAttribute('aria-disabled', 'true');
    // the reason stands on the page, not only in the button's title, as "Create sprint" says its own at the most sprints
    const why = screen.getByTestId('backlog.start.active');
    expect(why).toBeVisible();
    expect(why).toHaveTextContent('The board has an active sprint: complete it first.');
    expect(start).toHaveAttribute('aria-describedby', why.id);
    fireEvent.click(start);
    expect(screen.queryByTestId('backlog.start.dialog')).toBeNull();
  });

  it('says no reason for "Start sprint" while no sprint is active', async () => {
    const w = await backlogWorld();
    w.sprints = [{ id: S2, number: 2, state: 'planned' }];
    await opened(w);
    expect(within(part(S2)).getByTestId('backlog.sprint.start')).not.toHaveAttribute('aria-disabled');
    expect(within(part(S2)).getByTestId('backlog.sprint.start')).not.toHaveAttribute('aria-describedby');
    expect(screen.queryByTestId('backlog.start.active')).toBeNull();
  });

  it('completes the active sprint into a planned one and says what the hub moved', async () => {
    const w = await backlogWorld();
    w.t.client.on(`POST /v1/orgs/${w.t.org}/sprints/${S1}/complete`, () => ({
      sprint: sprintBody(S1, 1, 'closed'),
      moved: 3,
      to_backlog: 1,
    }));
    await opened(w);
    fireEvent.click(within(part(S1)).getByTestId('backlog.sprint.complete'));
    const dialog = await screen.findByTestId('backlog.complete.dialog');
    fireEvent.change(within(dialog).getByTestId('backlog.complete.to'), { target: { value: S2 } });
    fireEvent.click(within(dialog).getByTestId('backlog.complete.dialog.save'));
    await waitFor(() =>
      expect(screen.getByTestId('backlog.done')).toHaveTextContent(
        'Sprint 1 was completed: 3 tasks moved on to Sprint 2, 1 task to the backlog.',
      ),
    );
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/sprints/${S1}/complete`)[0]!.body).toEqual({ to_sprint_id: S2 });
  });

  it("archives a planned sprint, and says a refusal of the hub in the dialog's words", async () => {
    const w = await backlogWorld();
    const path = `POST /v1/orgs/${w.t.org}/sprints/${S2}/archive`;
    w.t.client.on(path, () => {
      throw new HubError('conflict', 409, { reason: 'state' });
    });
    await opened(w);
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.archive'));
    const dialog = await screen.findByTestId('backlog.archive.dialog');
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.save'));
    expect(await within(dialog).findByTestId('backlog.archive.dialog.failed')).toHaveTextContent('changed meanwhile');
    w.t.client.on(path, () => ({ sprint: sprintBody(S2, 2, 'planned'), to_backlog: 0 }));
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.save'));
    await waitFor(() =>
      expect(screen.getByTestId('backlog.done')).toHaveTextContent('Sprint 2 was archived: 0 tasks to the backlog.'),
    );
  });

  it('reads the backlog again when a dialog that saw a refusal closes', async () => {
    const w = await backlogWorld();
    w.sprints = [{ id: S2, number: 2, state: 'planned' }];
    w.t.client.on(`POST /v1/orgs/${w.t.org}/sprints/${S2}/start`, () => {
      // another person started it first
      throw new HubError('conflict', 409, { reason: 'state' });
    });
    await opened(w);
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.start'));
    const dialog = await screen.findByTestId('backlog.start.dialog');
    fireEvent.click(within(dialog).getByTestId('backlog.start.dialog.save'));
    expect(await within(dialog).findByTestId('backlog.start.dialog.failed')).toHaveTextContent('changed meanwhile');
    const reads = w.t.client.of(BACKLOG(w)).length;
    w.sprints = [{ id: S2, number: 2, state: 'active' }];
    fireEvent.click(within(dialog).getByTestId('backlog.start.dialog.cancel'));
    await waitFor(() => expect(w.t.client.of(BACKLOG(w)).length).toBe(reads + 1));
    await waitFor(() => expect(within(part(S2)).getByTestId('backlog.sprint.state')).toHaveTextContent('Active'));
  });

  it('reads nothing again when a dialog closes that saw no refusal', async () => {
    const w = await backlogWorld();
    await opened(w);
    const reads = w.t.client.of(BACKLOG(w)).length;
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.archive'));
    const dialog = await screen.findByTestId('backlog.archive.dialog');
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.cancel'));
    expect(screen.queryByTestId('backlog.archive.dialog')).toBeNull();
    expect(w.t.client.of(BACKLOG(w)).length).toBe(reads);
  });

  it('says an archive repeated after a lost answer without a count the hub no longer knows', async () => {
    const w = await backlogWorld();
    w.parts[S2] = { ids: [B] };
    w.parts.backlog = { ids: [C] };
    const path = `POST /v1/orgs/${w.t.org}/sprints/${S2}/archive`;
    w.t.client.on(path, () => {
      // the hub archived it, but its answer was lost on the way
      throw new TypeError('Failed to fetch');
    });
    await opened(w);
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.archive'));
    const dialog = await screen.findByTestId('backlog.archive.dialog');
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.save'));
    await within(dialog).findByTestId('backlog.archive.dialog.failed');
    // the repetition: the hub changes nothing and answers 0 tasks moved
    w.t.client.on(path, () => ({
      sprint: { ...sprintBody(S2, 2, 'planned'), archived_at: '2026-12-24' },
      to_backlog: 0,
    }));
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.save'));
    await waitFor(() =>
      expect(screen.getByTestId('backlog.done')).toHaveTextContent(
        'Sprint 2 is archived, and its tasks are in the backlog.',
      ),
    );
    expect(screen.getByTestId('backlog.done')).not.toHaveTextContent('0 tasks');
  });

  it('says an archive repeated after an answer lost as HubError on a sprint shown empty without a count', async () => {
    const w = await backlogWorld();
    w.parts[S2] = { ids: [] };
    const path = `POST /v1/orgs/${w.t.org}/sprints/${S2}/archive`;
    w.t.client.on(path, () => {
      // the hub archived it, but its answer was lost: the client says so as `HubError('unavailable', 0)`
      throw new HubError('unavailable', 0);
    });
    await opened(w);
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.archive'));
    const dialog = await screen.findByTestId('backlog.archive.dialog');
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.save'));
    await within(dialog).findByTestId('backlog.archive.dialog.failed');
    w.t.client.on(path, () => ({
      sprint: { ...sprintBody(S2, 2, 'planned'), archived_at: '2026-12-24' },
      to_backlog: 0,
    }));
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.save'));
    await waitFor(() =>
      expect(screen.getByTestId('backlog.done')).toHaveTextContent(
        'Sprint 2 is archived, and its tasks are in the backlog.',
      ),
    );
    expect(screen.getByTestId('backlog.done')).not.toHaveTextContent('0 tasks');
  });

  it('says a start of a sprint archived meanwhile in its own words', async () => {
    const w = await backlogWorld();
    w.sprints = [{ id: S2, number: 2, state: 'planned' }];
    w.t.client.on(`POST /v1/orgs/${w.t.org}/sprints/${S2}/start`, () => {
      throw new HubError('conflict', 409, { reason: 'archived' });
    });
    await opened(w);
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.start'));
    const dialog = await screen.findByTestId('backlog.start.dialog');
    fireEvent.click(within(dialog).getByTestId('backlog.start.dialog.save'));
    const failed = await within(dialog).findByTestId('backlog.start.dialog.failed');
    expect(failed).toHaveTextContent('The sprint or its board was archived meanwhile. Nothing was changed;');
    expect(failed).not.toHaveTextContent('started');
  });

  // the hub refuses a save and an archive of an archived sprint or board with the same 409 `archived`
  // (`agent_hub.workplan.store`): the words hold for every dialog, not only for the start
  it('says a save of a sprint whose board was archived meanwhile in words true for the save', async () => {
    const w = await backlogWorld();
    await opened(w);
    fireEvent.click(screen.getByTestId('backlog.create'));
    const dialog = await screen.findByTestId('backlog.create.dialog');
    const id = within(dialog)
      .getByTestId('backlog.create.name')
      .id.replace(/-name$/, '');
    w.t.client.on(`PUT /v1/orgs/${w.t.org}/sprints/${id}`, () => {
      throw new HubError('conflict', 409, { reason: 'archived' });
    });
    fireEvent.click(within(dialog).getByTestId('backlog.create.dialog.save'));
    const failed = await within(dialog).findByTestId('backlog.create.dialog.failed');
    expect(failed).toHaveTextContent('The sprint or its board was archived meanwhile. Nothing was changed;');
    expect(failed).not.toHaveTextContent('started');
  });

  it('says an archive of a sprint archived meanwhile in words true for the archive', async () => {
    const w = await backlogWorld();
    w.t.client.on(`POST /v1/orgs/${w.t.org}/sprints/${S2}/archive`, () => {
      throw new HubError('conflict', 409, { reason: 'archived' });
    });
    await opened(w, 'de');
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.archive'));
    const dialog = await screen.findByTestId('backlog.archive.dialog');
    fireEvent.click(within(dialog).getByTestId('backlog.archive.dialog.save'));
    const failed = await within(dialog).findByTestId('backlog.archive.dialog.failed');
    expect(failed).toHaveTextContent('Der Sprint oder sein Board wurde inzwischen archiviert. Nichts wurde geändert;');
    expect(failed).not.toHaveTextContent('gestartet');
  });

  it('says an archive another person did first without a count', async () => {
    const w = await backlogWorld();
    w.parts[S2] = { ids: [B] };
    w.t.client.on(`POST /v1/orgs/${w.t.org}/sprints/${S2}/archive`, () => ({
      sprint: { ...sprintBody(S2, 2, 'planned'), archived_at: '2026-12-24' },
      to_backlog: 0,
    }));
    await opened(w);
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.archive'));
    fireEvent.click(
      within(await screen.findByTestId('backlog.archive.dialog')).getByTestId('backlog.archive.dialog.save'),
    );
    await waitFor(() =>
      expect(screen.getByTestId('backlog.done')).toHaveTextContent(
        'Sprint 2 is archived, and its tasks are in the backlog.',
      ),
    );
  });
});

describe('the full list of a part', () => {
  it('appends a page without a task an earlier page already holds', async () => {
    const w = await backlogWorld();
    const path = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/backlog/tasks`;
    w.t.client.on(path, (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      // a task ranked anew between the two reads stands on both pages
      return cursor === null
        ? { tasks: [w.rows[A], w.rows[B]], readers: [], next_cursor: 'page2', total: 3, estimate: 9, more: false }
        : { tasks: [w.rows[B], w.rows[C]], readers: [], next_cursor: null, total: 3, estimate: 9, more: false };
    });
    mount(w.t, '/backlog/tasks');
    await waitFor(() =>
      expect(screen.getAllByTestId('backlog.page.item').map((entry) => entry.dataset.task)).toEqual([A, B]),
    );
    fireEvent.click(screen.getByRole('button', { name: /load more/i }));
    await waitFor(() =>
      expect(screen.getAllByTestId('backlog.page.item').map((entry) => entry.dataset.task)).toEqual([A, B, C]),
    );
  });
});

describe('a board without sprints', () => {
  it('shows the tasks not yet begun, without sprints, planning or "Create sprint"', async () => {
    const w = await backlogWorld();
    w.mode = 'kanban';
    await opened(w);
    expect(screen.getByTestId('backlog.kanban')).toHaveTextContent('has no sprints');
    expect(explained('backlog.kanban.info')).toBe('The backlog shows the tasks not yet begun.');
    expect(screen.getAllByTestId('backlog.part').map((entry) => entry.dataset.part)).toEqual(['backlog']);
    expect(screen.queryByTestId('backlog.create')).toBeNull();
    expect(within(item(B)).queryByTestId('backlog.task.handle')).toBeNull();
    expect(within(item(B)).queryByTestId('backlog.task.menu')).toBeNull();
    expect(w.t.client.of(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/sprints`)).toHaveLength(0);
  });
});

describe('the sprint on the board', () => {
  function onBoard(w: BacklogWorld) {
    const view = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/view`;
    w.t.client.on(view, (_body, target) => {
      const sprint = new URLSearchParams(target.split('?')[1] ?? '').get('sprint') ?? S1;
      return {
        board: boardBody(w),
        sprint: { sprint_id: sprint },
        columns: [
          {
            column_id: COLUMN,
            statuses: ['todo'],
            wip_max: null,
            count: 1,
            wip_count: 1,
            over_limit: false,
            estimate: 5,
            cards: [rowOf(w, A)],
          },
        ],
        summary: {
          total: 1,
          estimate: 5,
          by_category: { todo: 1, inProgress: 0, completed: 0 },
          sprint: {
            sprint_id: sprint,
            state: sprint === S1 ? 'active' : 'planned',
            unit: 'points',
            estimate: { total: 5, todo: 5, inProgress: 0, completed: 0 },
            tasks: { total: 1, todo: 1, inProgress: 0, completed: 0 },
            days: sprint === S1 ? { total: 14, elapsed: 4, remaining: 10 } : null,
          },
        },
        readers: [],
      };
    });
    return view;
  }

  it("shows the sprint's health and lets the person choose another open sprint", async () => {
    const w = await backlogWorld();
    const view = onBoard(w);
    mount(w.t, '/board');
    const health = await screen.findByTestId('board.sprint.health');
    await waitFor(() => expect(within(health).getByTestId('board.sprint.health.name')).toHaveTextContent('Sprint 1'));
    expect(within(health).getByTestId('board.sprint.health.days')).toHaveTextContent('Day 4 of 14, 10 left');
    expect(within(health).getByTestId('board.sprint.health.todo')).toHaveTextContent('1 task, 5 story points');
    const choice = await screen.findByTestId('board.sprint.choice');
    fireEvent.change(choice, { target: { value: S2 } });
    await waitFor(() => expect(w.t.client.of(view).some((call) => call.target.includes(`sprint=${S2}`))).toBe(true));
    expect(screen.getByTestId('backlog.address')).toHaveTextContent(`sprint=${S2}`);
    await waitFor(() => expect(screen.getByTestId('board.sprint.health.days')).toHaveTextContent('No days set'));
    expect(screen.getByTestId('board.backlog')).toHaveAttribute('href', `/o/${w.t.org}/topics/${TOPIC}/backlog`);
  });

  it('names the active sprint once in the choice, as "Active sprint"', async () => {
    const w = await backlogWorld();
    onBoard(w);
    mount(w.t, `/board?sprint=${S1}`);
    const choice = await screen.findByTestId('board.sprint.choice');
    await waitFor(() =>
      expect(
        within(choice)
          .getAllByRole('option')
          .map((entry) => entry.textContent),
      ).toEqual(['Active sprint', 'Sprint 2 (Planned)']),
    );
    expect(choice).toHaveValue('');
  });

  it('asks a Kanban board for no sprint', async () => {
    const w = await backlogWorld();
    w.mode = 'kanban';
    const view = onBoard(w);
    mount(w.t, `/board?sprint=${S2}`);
    await waitFor(() => expect(w.t.client.of(view).length).toBeGreaterThan(0));
    expect(w.t.client.of(view).every((call) => !call.target.includes('sprint='))).toBe(true);
    expect(screen.queryByTestId('board.sprint.choice')).toBeNull();
  });
});

describe('with the switch', () => {
  it('is a view of a topic while work management is on, and none while it is off', () => {
    expect(topicViews().find((view) => view.id === 'backlog')).toMatchObject({ path: 'backlog', order: 20 });
    expect(servedViews(topicViews(), () => false).map((view) => view.id)).not.toContain('backlog');
    expect(servedViews(topicViews(), (feature) => feature === WORK_MANAGEMENT).map((view) => view.id)).toContain(
      'backlog',
    );
  });

  it('reads in German without a sharp s', async () => {
    const w = await backlogWorld();
    await opened(w, 'de');
    expect(screen.getByTestId('backlog.head')).toHaveTextContent('Backlog von');
    expect(screen.getByTestId('backlog').textContent).not.toMatch(/ß/);
    // the days by the German language, never raw
    expect(within(part(S1)).getByTestId('backlog.sprint.days')).toHaveTextContent('21. Dez. 2026 bis 3. Jan. 2027');
    expect(screen.getByTestId('backlog').textContent).not.toMatch(/\d{4}-\d{2}-\d{2}/);
  });
});

const BOARDS_OF = (w: BacklogWorld) => `GET /v1/orgs/${w.t.org}/topics/${TOPIC}/boards`;
const OTHER_BOARD = '0190f000-0000-7000-8000-00000000b002';

describe('what the backlog says of its reads', () => {
  it('says a failed read of the boards and of the backlog, each with "Try again"', async () => {
    const w = await backlogWorld();
    let fail = true;
    w.t.client.on(BOARDS_OF(w), () => {
      if (fail) throw new HubError('unavailable', 503);
      return { boards: [boardBody(w)], live: 1, archived: 0 };
    });
    let broken = true;
    w.t.client.on(BACKLOG(w), () => {
      if (broken) throw new HubError('unavailable', 503);
      return backlogAnswer(w);
    });
    mount(w.t);
    expect(screen.getByTestId('backlog.boards.loading')).toBeInTheDocument();
    expect(await screen.findByTestId('backlog.boards.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('backlog.head')).toHaveTextContent('Payments');
    fail = false;
    fireEvent.click(screen.getByTestId('backlog.boards.reload'));
    expect(await screen.findByTestId('backlog.read.failed')).toHaveAttribute('data-code', 'unavailable');
    broken = false;
    fireEvent.click(screen.getByTestId('backlog.read.reload'));
    await waitFor(() => expect(tasks('backlog')).toEqual([B, C]));
  });

  it('keeps the backlog read before when the read after a move fails, and says so', async () => {
    const w = await backlogWorld();
    await opened(w);
    w.t.client.on('POST /v1/tasks/rank', () => ({ tasks: [w.rows[C]] }));
    w.t.client.on(BACKLOG(w), () => {
      throw new HubError('unavailable', 503);
    });
    // the first task has nothing above it: its arrow does nothing
    fireEvent.click(within(item(B)).getByTestId('backlog.task.up'));
    expect(w.t.client.of('POST /v1/tasks/rank')).toHaveLength(0);
    fireEvent.click(within(item(C)).getByTestId('backlog.task.up'));
    await waitFor(() => expect(w.t.client.of('POST /v1/tasks/rank')).toHaveLength(1));
    expect(w.t.client.of('POST /v1/tasks/rank')[0]!.body).toEqual({ task_ids: [C], before_task_id: B });
    expect(await screen.findByTestId('backlog.stale.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(tasks('backlog')).toEqual([B, C]);
  });

  it('chooses another board and writes nothing of the read of the board left, answered or failed', async () => {
    const w = await backlogWorld();
    const other = { ...boardBody(w), board_id: OTHER_BOARD };
    w.t.client.on(BOARDS_OF(w), () => ({ boards: [boardBody(w), other], live: 2, archived: 0 }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${OTHER_BOARD}/sprints`, () => ({
      sprints: [],
      next_before: null,
      total: 0,
    }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${OTHER_BOARD}/backlog`, () => ({
      ...backlogAnswer(w),
      board: other,
      sprints: [],
      sprints_planned: 0,
    }));
    for (const end of ['answered', 'failed'] as const) {
      const read = held<unknown>();
      w.t.client.on(BACKLOG(w), () => read.promise);
      mount(w.t, `/backlog?board=${BOARD}`);
      const choice = await screen.findByTestId('backlog.board.choice');
      expect(screen.getByTestId('backlog.board')).toHaveAttribute(
        'href',
        `/o/${w.t.org}/topics/${TOPIC}/board?board=${BOARD}`,
      );
      fireEvent.change(choice, { target: { value: OTHER_BOARD } });
      await waitFor(() => expect(tasks('backlog')).toEqual([B, C]));
      await act(async () => {
        if (end === 'answered') read.resolve(backlogAnswer(w));
        else read.reject(new HubError('unavailable', 503));
      });
      expect(screen.getByTestId('backlog')).toHaveAttribute('data-board', OTHER_BOARD);
      expect(screen.getAllByTestId('backlog.part').map((entry) => entry.dataset.part)).toEqual(['backlog']);
      expect(screen.queryByTestId('backlog.stale.failed')).toBeNull();
      cleanup();
    }
  });
});

describe('what the backlog shows of its parts', () => {
  it('names a sprint and its goal by its sealed profile, and a task by its person or its loading title', async () => {
    const w = await backlogWorld();
    putSealed(w.t.store, w.t.org, [
      sealed(w.t.org, 300, 'sprint.profile', S1, { name: 'Refunds', goal: 'Every refund within a day' }),
    ]);
    w.rows[B] = { ...w.rows[B]!, assignee_id: w.t.me.id } as TaskRow;
    w.rows[C] = taskRow(w.t, { task_id: C, topic_id: TOPIC, status: 'todo' }) as TaskRow;
    w.t.store.update('events', ({ [w.t.wg]: _gone, ...rest }) => rest);
    putTasks(w.t.store, [w.rows[B]!, w.rows[C]!]);
    await opened(w);
    expect(within(part(S1)).getByTestId('backlog.sprint.name')).toHaveTextContent('Refunds');
    expect(within(part(S1)).getByTestId('backlog.sprint.goal')).toHaveTextContent('Every refund within a day');
    expect(item(B)).toHaveTextContent('Ada Lovelace');
    expect(within(item(C)).getByTestId('backlog.task.link')).toHaveTextContent('Loading title');
    expect(within(item(C)).queryByTestId('backlog.task.points')).toBeNull();
  });

  it("counts in the board's unit, says when the backlog holds more than the hub counts, and which task is the last shown", async () => {
    const w = await backlogWorld();
    for (const [unit, figures] of [
      ['tasks', /2 tasks$/],
      ['time', /2 tasks, .*1h/],
    ] as const) {
      const board = { ...boardBody(w), estimate_unit: unit };
      w.t.client.on(BOARDS_OF(w), () => ({ boards: [board], live: 1, archived: 0 }));
      w.t.client.on(BACKLOG(w), () => {
        const answer = backlogAnswer(w);
        return { ...answer, board, backlog: { ...(answer.backlog as object), estimate: 3600, more: unit === 'tasks' } };
      });
      await opened(w);
      expect(within(part('backlog')).getByTestId('backlog.part.figures')).toHaveTextContent(figures);
      const down = within(item(C)).getByTestId('backlog.task.down');
      expect(down).toHaveAttribute('aria-disabled', 'true');
      if (unit === 'tasks') {
        expect(within(part('backlog')).getByTestId('backlog.part.figures')).toHaveTextContent(/more than/i);
        expect(within(part('backlog')).getByTestId('backlog.part.all')).toBeInTheDocument();
        expect(down).toHaveAttribute('title');
      } else {
        expect(down).not.toHaveAttribute('title');
      }
      cleanup();
    }
  });

  it('says the empty parts, and the computed board of a topic without one of its own', async () => {
    const w = await backlogWorld();
    w.parts = { [S1]: { ids: [] }, [S2]: { ids: [] }, backlog: { ids: [] } };
    await opened(w);
    expect(within(part(S1)).getByTestId('backlog.part.empty')).not.toHaveTextContent(/^$/);
    expect(within(part('backlog')).getByTestId('backlog.part.empty')).not.toHaveTextContent(/^$/);
    cleanup();
    const computed = { ...boardBody(w), mode: 'kanban', computed: true };
    w.t.client.on(BOARDS_OF(w), () => ({ boards: [computed], live: 0, archived: 0 }));
    await opened(w);
    const own = screen.getByTestId('backlog.kanban').textContent;
    expect(own).not.toBe('');
    cleanup();
    w.t.client.on(BOARDS_OF(w), () => ({ boards: [{ ...computed, computed: false }], live: 1, archived: 0 }));
    await opened(w);
    expect(screen.getByTestId('backlog.kanban').textContent).not.toBe(own);
  });

  it('creates no further sprint at the most open sprints of a board, and says why', async () => {
    const w = await backlogWorld();
    w.sprints = Array.from({ length: 20 }, (_, at) => ({
      id: `0190f000-0000-7000-8000-00000000d0${String(at).padStart(2, '0')}`,
      number: at + 1,
      state: 'planned' as const,
    }));
    await opened(w);
    const create = screen.getByTestId('backlog.create');
    expect(create).toHaveAttribute('aria-disabled', 'true');
    expect(create).toHaveAccessibleDescription(screen.getByTestId('backlog.create.full').textContent!);
    fireEvent.click(create);
    expect(screen.queryByTestId('backlog.create.dialog')).toBeNull();
    // without an active sprint the first planned one stands open; a person closes it
    const toggle = within(part(w.sprints[0]!.id)).getByTestId('backlog.sprint.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
  });
});

describe('a move on the backlog', () => {
  const choose = (task: string, target: string) => {
    fireEvent.click(within(item(task)).getByTestId('backlog.task.menu'));
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === target)!,
    );
  };

  it('moves a task by its handle back to the backlog, and an empty part says where it would go', async () => {
    const w = await backlogWorld();
    w.parts = { [S1]: { ids: [A] }, [S2]: { ids: [] }, backlog: { ids: [] } };
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => {
      w.parts = { [S1]: { ids: [] }, [S2]: { ids: [] }, backlog: { ids: [A] } };
      return { task: w.rows[A] };
    });
    await opened(w);
    const press = (key: string) => fireEvent.keyDown(within(item(A)).getByTestId('backlog.task.handle'), { key });
    const empty = within(part('backlog')).getByTestId('backlog.part.empty').textContent;
    press(' ');
    expect(within(part('backlog')).getByTestId('backlog.part.empty').textContent).not.toBe(empty);
    press('ArrowRight');
    press('ArrowRight');
    press('Enter');
    await waitFor(() => expect(tasks('backlog')).toEqual([A]));
    expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)[0]!.body).toMatchObject({ sprint_id: null });
  });

  it('says a refusal of another reason in the shared words, and one of a task no longer shown above the parts', async () => {
    const w = await backlogWorld();
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => {
      w.parts.backlog = { ids: [C] };
      throw new HubError('forbidden', 403);
    });
    await opened(w);
    choose(B, S1);
    const refused = await screen.findByTestId('backlog.refused');
    expect(refused).toHaveTextContent(/may not/);
    expect(screen.queryByTestId('backlog.task.refused')).toBeNull();
    fireEvent.click(within(refused).getByTestId('backlog.refused.dismiss'));
    await waitFor(() => expect(screen.queryByTestId('backlog.refused')).toBeNull());
  });

  it('shows a move that still waits when the page is opened again, once, where the hub holds the task already', async () => {
    const w = await backlogWorld();
    const write = held<unknown>();
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => write.promise);
    await opened(w);
    choose(B, S1);
    await waitFor(() => expect(tasks(S1)).toEqual([B, A]));
    expect(tasks('backlog')).toEqual([C]);
    // while it waits no act on a sprint opens
    fireEvent.click(within(part(S1)).getByTestId('backlog.sprint.complete'));
    expect(screen.queryByTestId('backlog.complete.dialog')).toBeNull();
    cleanup();
    w.parts = { [S1]: { ids: [A, B] }, [S2]: { ids: [] }, backlog: { ids: [C] } };
    await opened(w);
    expect(tasks(S1)).toEqual([A, B]);
    expect(within(item(B)).getByTestId('backlog.task.pending')).toBeInTheDocument();
    await act(async () => write.resolve({ task: w.rows[B] }));
    await waitFor(() => expect(within(item(B)).queryByTestId('backlog.task.pending')).toBeNull());
    expect(tasks(S1)).toEqual([A, B]);
  });

  it('writes nothing for a task the store no longer holds', async () => {
    const w = await backlogWorld();
    await opened(w);
    fireEvent.click(within(item(B)).getByTestId('backlog.task.menu'));
    const target = within(screen.getByTestId('backlog.task.menu.list'))
      .getAllByTestId('backlog.task.menu.item')
      .find((entry) => entry.dataset.target === S1)!;
    w.t.client.on(BACKLOG(w), () => {
      throw new HubError('unauthorized', 401);
    });
    await act(async () => {
      w.t.store.update('tasks', (state) => {
        const { [B]: _gone, ...rest } = state.tasks;
        return { ...state, tasks: rest };
      });
      fireEvent.click(target);
    });
    await waitFor(() => expect(screen.getByTestId('backlog.live')).toHaveTextContent('Loading title'));
    expect(w.t.client.of(`PUT /v1/tasks/${B}/fields`)).toHaveLength(0);
  });
});

describe('the full list of a part and its reads', () => {
  const PAGE = (w: BacklogWorld) => `GET /v1/orgs/${w.t.org}/boards/${BOARD}/backlog/tasks`;
  const page = (rows: unknown[], next: string | null = null) => ({
    tasks: rows,
    readers: [],
    next_cursor: next,
    total: 2,
    estimate: 6,
    more: false,
  });
  const shown = () => screen.queryAllByTestId('backlog.page.item').map((entry) => entry.dataset.task);

  it('reads again after a failure of the boards, of the first page and of a later one, and keeps what it read', async () => {
    const w = await backlogWorld();
    let failing: 'boards' | '' | 'c1' | null = 'boards';
    w.t.client.on(BOARDS_OF(w), () => {
      if (failing === 'boards') throw new HubError('unavailable', 503);
      return { boards: [boardBody(w)], live: 1, archived: 0 };
    });
    w.t.client.on(PAGE(w), (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      if (failing === (cursor ?? '')) throw new HubError('unavailable', 503);
      return cursor === null ? page([w.rows[B]], 'c1') : page([w.rows[C]]);
    });
    mount(w.t, `/backlog/tasks?board=${BOARD}`);
    expect(screen.getByTestId('backlog.page.empty')).toHaveAttribute('data-state', 'loading');
    expect(await screen.findByTestId('backlog.page.failed')).toHaveTextContent(/could not be read/);
    failing = '';
    fireEvent.click(screen.getByTestId('backlog.page.retry'));
    await waitFor(() => expect(w.t.client.of(PAGE(w))).toHaveLength(1));
    await screen.findByTestId('backlog.page.retry');
    failing = 'c1';
    fireEvent.click(screen.getByTestId('backlog.page.retry'));
    await waitFor(() => expect(shown()).toEqual([B]));
    fireEvent.click(screen.getByRole('button', { name: /load more/i }));
    expect(await screen.findByTestId('backlog.page.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(shown()).toEqual([B]);
    failing = null;
    fireEvent.click(screen.getByRole('button', { name: /load more/i }));
    await waitFor(() => expect(shown()).toEqual([B, C]));
    expect(screen.queryByTestId('backlog.page.failed')).toBeNull();
    expect(screen.getByTestId('backlog.page.back')).toHaveAttribute(
      'href',
      `/o/${w.t.org}/topics/${TOPIC}/backlog?board=${BOARD}`,
    );
  });

  it('names the sprint by its number, without one while the hub answers none, and says an empty part', async () => {
    const w = await backlogWorld();
    w.t.client.on(PAGE(w), () => page([]));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/sprints/${S1}`, () => ({ sprint: sprintBody(S1, 1, 'active') }));
    mount(w.t, `/backlog/sprints/${S1}`);
    await waitFor(() => expect(screen.getByTestId('backlog.page.empty')).toHaveAttribute('data-state', 'ready'));
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Sprint 1'));
    const sprintEmpty = screen.getByTestId('backlog.page.empty').textContent;
    cleanup();
    w.t.client.on(`GET /v1/orgs/${w.t.org}/sprints/${S1}`, () => {
      throw new HubError('not_found', 404);
    });
    mount(w.t, `/backlog/sprints/${S1}`);
    await waitFor(() => expect(screen.getByTestId('backlog.page.empty')).toHaveAttribute('data-state', 'ready'));
    expect(screen.getByRole('heading', { level: 1 })).not.toHaveTextContent('Sprint 1');
    cleanup();
    mount(w.t, '/backlog/tasks');
    await waitFor(() => expect(screen.getByTestId('backlog.page.empty')).toHaveAttribute('data-state', 'ready'));
    expect(screen.getByTestId('backlog.page.empty').textContent).not.toBe(sprintEmpty);
  });

  it('shows a task by its person and points, or by its loading title', async () => {
    const w = await backlogWorld();
    w.rows[A] = { ...w.rows[A]!, assignee_id: w.t.me.id } as TaskRow;
    const D = '0190f000-0000-7000-8000-0000000000a4';
    const untitled = taskRow(w.t, { task_id: D, topic_id: TOPIC, status: 'todo' });
    w.t.client.on(PAGE(w), () => page([w.rows[A], untitled]));
    mount(w.t, '/backlog/tasks');
    await waitFor(() => expect(shown()).toEqual([A, D]));
    const rows = screen.getAllByTestId('backlog.page.row');
    expect(rows[0]).toHaveTextContent('Ada Lovelace');
    expect(within(rows[0]!).getByTestId('backlog.page.points')).toHaveTextContent('5 story points');
    expect(within(rows[1]!).getByTestId('backlog.page.link')).toHaveTextContent('Loading title');
    expect(within(rows[1]!).queryByTestId('backlog.page.points')).toBeNull();
  });
});

describe('the addresses and the rights of the backlog', () => {
  it("keeps the board of the address on a part's full list, and none where the address names none", async () => {
    const w = await backlogWorld();
    w.parts[S1] = { ids: [A], count: 7 };
    for (const [asked, kept] of [
      [`?board=${BOARD}`, `?board=${BOARD}`],
      ['?board=', ''],
    ] as const) {
      mount(w.t, `/backlog${asked}`);
      await waitFor(() => expect(screen.getByTestId('backlog.body')).toHaveAttribute('data-read', 'true'));
      const topic = `/o/${w.t.org}/topics/${TOPIC}`;
      expect(within(part(S1)).getByTestId('backlog.part.all')).toHaveAttribute(
        'href',
        `${topic}/backlog/sprints/${S1}${kept}`,
      );
      expect(screen.getByTestId('backlog.board')).toHaveAttribute('href', `${topic}/board${kept}`);
      cleanup();
    }
  });

  it('shows a task without its controls to a reader who may not write in its workgroup', async () => {
    const w = await backlogWorld();
    w.rows[B] = task(w.t, B, { issue_type: 'story', status: 'todo', points: 1 } as never, 'Receipt');
    w.t.store.update('orgs', (orgs) => {
      const entry = orgs.byId[w.t.org]!;
      type Log = NonNullable<typeof entry.log>;
      const state = Object.create(entry.log!.state) as Log['state'];
      state.canWriteWg = () => false;
      const log = Object.create(entry.log!, { state: { value: state } }) as Log;
      return { ...orgs, byId: { ...orgs.byId, [w.t.org]: { ...entry, log } } };
    });
    await opened(w);
    expect(within(item(B)).getByTestId('backlog.task.points')).toHaveTextContent(/^1 story point$/);
    for (const control of ['controls', 'handle', 'menu', 'up', 'down']) {
      expect(within(item(B)).queryByTestId(`backlog.task.${control}`)).toBeNull();
    }
  });
});

describe('a refused move and the sprint it named', () => {
  const plan = (task: string, target: string) => {
    fireEvent.click(within(item(task)).getByTestId('backlog.task.menu'));
    fireEvent.click(
      within(screen.getByTestId('backlog.task.menu.list'))
        .getAllByTestId('backlog.task.menu.item')
        .find((entry) => entry.dataset.target === target)!,
    );
  };

  it('names a sprint gone since an earlier visit by its sealed name or as a sprint, never by its ID', async () => {
    const w = await backlogWorld();
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => {
      w.sprints = w.sprints.filter((entry) => entry.id !== S2);
      throw new HubError('request_invalid', 400, { pointers: ['/sprint_id'] });
    });
    await opened(w);
    plan(B, S2);
    await screen.findByTestId('backlog.task.refused');
    cleanup();
    // the page opened again shows the refusal it kept; this visit never read the sprint
    await opened(w);
    const refused = screen.getByTestId('backlog.task.refused');
    expect(refused).toHaveTextContent('Sprint no longer takes tasks');
    expect(refused).not.toHaveTextContent(S2);
    await act(async () =>
      putSealed(w.t.store, w.t.org, [sealed(w.t.org, 300, 'sprint.profile', S2, { name: 'Refunds' })]),
    );
    expect(screen.getByTestId('backlog.task.refused')).toHaveTextContent('Refunds no longer takes tasks');
  });

  it("asks a task's own type whether it follows its parent", async () => {
    const w = await backlogWorld();
    const parent = '0190f000-0000-7000-8000-0000000000af';
    const fields = { issue_type: 'custom', type_id: parent, parent_id: parent, status: 'todo' };
    w.rows[C] = task(w.t, C, fields as never, 'Refund');
    w.t.client.on(`PUT /v1/tasks/${C}/fields`, () => {
      throw new HubError('request_invalid', 400, { pointers: ['/sprint_id'] });
    });
    await opened(w);
    plan(C, S2);
    // a type this browser has not read counts as a standard one, which follows no parent
    expect(await screen.findByTestId('backlog.task.refused')).toHaveTextContent('Sprint 2 no longer takes tasks');
    // the type read as one of sub-tasks: its tasks follow their parent, and the next refusal says so
    await act(async () =>
      putTypes(w.t.store, w.t.org, { [parent]: { level: 'subtask', icon: 'feature', color: 'blue' } }),
    );
    fireEvent.click(screen.getByTestId('backlog.task.refused.dismiss'));
    plan(C, S2);
    expect(await screen.findByTestId('backlog.task.refused')).toHaveTextContent('of its parent');
  });
});

describe('the dialogs of the planning', () => {
  const EVENTS = 'POST /v1/events';
  /** The dialog "Create sprint" with the hub storing the sprint under its ID. */
  async function creating(w: BacklogWorld) {
    await opened(w);
    fireEvent.click(screen.getByTestId('backlog.create'));
    const dialog = await screen.findByTestId('backlog.create.dialog');
    const field = (name: string) => within(dialog).getByTestId(`backlog.create.${name}`);
    const path = `PUT /v1/orgs/${w.t.org}/sprints/${field('name').id.replace(/-name$/, '')}`;
    w.t.client.on(path, () => ({ sprint: sprintBody(path.slice(-36), 3, 'planned') }));
    const type = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });
    return { dialog, field, path, type, save: () => fireEvent.click(field('dialog.save')) };
  }

  it('refuse a name and a goal that are too long before anything is sent', async () => {
    const w = await backlogWorld();
    const { dialog, field, path, type, save } = await creating(w);
    type('name', 'x'.repeat(61));
    save();
    expect(within(dialog).getByTestId('backlog.dialog.problem')).toHaveTextContent('60');
    expect(field('name')).toHaveAttribute('aria-invalid', 'true');
    type('name', 'Refunds');
    type('goal', 'x'.repeat(1001));
    save();
    expect(within(dialog).getByTestId('backlog.dialog.problem')).toHaveTextContent(/1.?000/);
    expect(field('goal')).toHaveAttribute('aria-invalid', 'true');
    expect(w.t.client.of(path)).toHaveLength(0);
  });

  it('create a named sprint once: a name that failed is written again alone, and a second submit waits', async () => {
    const w = await backlogWorld();
    const { dialog, path, type, save } = await creating(w);
    w.t.client.on(EVENTS, () => {
      throw new HubError('unavailable', 503);
    });
    type('name', ' Refunds ');
    type('goal', 'Every refund within a day');
    save();
    expect(await within(dialog).findByTestId('backlog.create.dialog.failed')).toHaveTextContent(/its name/);
    const write = held<unknown>();
    w.t.client.on(EVENTS, () => write.promise);
    const sent = w.t.client.of(EVENTS).length;
    save();
    await waitFor(() => expect(w.t.client.of(EVENTS)).toHaveLength(sent + 1));
    expect(within(dialog).getByTestId('backlog.create.dialog.saving')).toBeInTheDocument();
    fireEvent.submit(within(dialog).getByTestId('backlog.create.dialog.form'));
    await act(async () => write.resolve({ results: [{ scope_id: w.t.org, scope_seq: 9000 }] }));
    await waitFor(() => expect(screen.getByTestId('backlog.done')).toHaveTextContent('Refunds was created.'));
    expect(w.t.client.of(EVENTS)).toHaveLength(sent + 1);
    expect(w.t.client.of(path)).toHaveLength(1);
  });

  it('close without a sprint, and say a sprint that stands without its name', async () => {
    const w = await backlogWorld();
    const first = await creating(w);
    const reads = w.t.client.of(BACKLOG(w)).length;
    fireEvent.click(first.field('dialog.cancel'));
    expect(screen.queryByTestId('backlog.create.dialog')).toBeNull();
    expect(screen.getByTestId('backlog.done')).toBeEmptyDOMElement();
    expect(w.t.client.of(BACKLOG(w))).toHaveLength(reads);
    cleanup();
    const second = await creating(w);
    w.t.client.on(EVENTS, () => {
      throw new HubError('unavailable', 503);
    });
    second.type('name', 'Refunds');
    second.save();
    await within(second.dialog).findByTestId('backlog.create.dialog.failed');
    const before = w.t.client.of(BACKLOG(w)).length;
    fireEvent.click(second.field('dialog.cancel'));
    expect(screen.getByTestId('backlog.done')).toHaveTextContent('created without a name');
    await waitFor(() => expect(w.t.client.of(BACKLOG(w))).toHaveLength(before + 1));
  });

  it('complete a sprint to the backlog; a refusal stays in the dialog, and closing it then reads again', async () => {
    const w = await backlogWorld();
    const path = `POST /v1/orgs/${w.t.org}/sprints/${S1}/complete`;
    const open = async () => {
      fireEvent.click(within(part(S1)).getByTestId('backlog.sprint.complete'));
      return within(await screen.findByTestId('backlog.complete.dialog'));
    };
    await opened(w);
    const reads = () => w.t.client.of(BACKLOG(w)).length;
    const start = reads();
    fireEvent.click((await open()).getByTestId('backlog.complete.dialog.cancel'));
    expect(reads()).toBe(start);
    w.t.client.on(path, () => {
      throw new HubError('conflict', 409, { reason: 'state' });
    });
    const refused = await open();
    fireEvent.click(refused.getByTestId('backlog.complete.dialog.save'));
    expect(await refused.findByTestId('backlog.complete.dialog.failed')).toHaveTextContent('changed meanwhile');
    fireEvent.click(refused.getByTestId('backlog.complete.dialog.cancel'));
    await waitFor(() => expect(reads()).toBe(start + 1));
    w.t.client.on(path, () => ({ sprint: sprintBody(S1, 1, 'closed'), moved: 0, to_backlog: 1 }));
    fireEvent.click((await open()).getByTestId('backlog.complete.dialog.save'));
    await waitFor(() => expect(screen.getByTestId('backlog.done')).toHaveTextContent('Sprint 1 was completed: '));
    expect(screen.getByTestId('backlog.done')).toHaveTextContent('1 task to the backlog.');
    expect(w.t.client.of(path).at(-1)!.body).toEqual({});
  });

  it('archive a sprint the backlog read again meanwhile no longer shows', async () => {
    const w = await backlogWorld();
    w.t.client.on('POST /v1/tasks/rank', () => ({ tasks: [w.rows[C]] }));
    let broken = false;
    w.t.client.on(BACKLOG(w), () => {
      if (broken) throw new HubError('unavailable', 503);
      return backlogAnswer(w);
    });
    await opened(w);
    broken = true;
    fireEvent.click(within(item(C)).getByTestId('backlog.task.up'));
    await screen.findByTestId('backlog.stale.failed');
    fireEvent.click(within(part(S2)).getByTestId('backlog.sprint.archive'));
    const dialog = within(await screen.findByTestId('backlog.archive.dialog'));
    broken = false;
    w.sprints = w.sprints.filter((entry) => entry.id !== S2);
    fireEvent.click(screen.getByTestId('backlog.stale.reload'));
    await waitFor(() => expect(screen.queryAllByTestId('backlog.part')).toHaveLength(2));
    w.t.client.on(`POST /v1/orgs/${w.t.org}/sprints/${S2}/archive`, () => ({
      sprint: sprintBody(S2, 2, 'planned'),
      to_backlog: 0,
    }));
    fireEvent.click(dialog.getByTestId('backlog.archive.dialog.save'));
    await waitFor(() => expect(screen.getByTestId('backlog.done')).toHaveTextContent('Sprint 2 was archived'));
  });
});

describe('the open sprints on the board', () => {
  const SPRINTS = (w: BacklogWorld) => `GET /v1/orgs/${w.t.org}/boards/${BOARD}/sprints`;
  function shownOnBoard(w: BacklogWorld) {
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/view`, () => ({
      board: boardBody(w),
      sprint: { sprint_id: S1 },
      columns: [],
      summary: {
        total: 0,
        estimate: 0,
        by_category: { todo: 0, inProgress: 0, completed: 0 },
        sprint: {
          sprint_id: S1,
          state: 'active',
          unit: 'points',
          estimate: { total: 0, todo: 0, inProgress: 0, completed: 0 },
          tasks: { total: 0, todo: 0, inProgress: 0, completed: 0 },
          days: null,
        },
      },
      readers: [],
    }));
  }

  it('says that they could not be read, and shows the goal of the sprint shown', async () => {
    const w = await backlogWorld();
    shownOnBoard(w);
    w.t.client.on(SPRINTS(w), () => {
      throw new HubError('unavailable', 503);
    });
    putSealed(w.t.store, w.t.org, [
      sealed(w.t.org, 300, 'sprint.profile', S1, { name: 'Refunds', goal: 'Every refund within a day' }),
    ]);
    mount(w.t, '/board');
    expect(await screen.findByTestId('board.sprints.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('board.sprint.choice')).toBeNull();
    expect(await screen.findByTestId('board.sprint.health.goal')).toHaveTextContent('Goal: Every refund within a day');
  });

  it('shows nothing of a board that answers or fails after another board was chosen', async () => {
    const w = await backlogWorld();
    const other = '0190f000-0000-7000-8000-00000000b002';
    const OTHER = `GET /v1/orgs/${w.t.org}/boards/${other}/sprints`;
    const wrapper = ({ children }: { readonly children: ReactNode }) => (
      <I18nProvider value={createI18n('en')}>
        <AppEnvProvider value={{ app: w.t.app, credentials: {} as never, origin: 'https://agent.test' }}>
          {children}
        </AppEnvProvider>
      </I18nProvider>
    );
    for (const end of ['answered', 'failed'] as const) {
      const [first, second] = [held<unknown>(), held<unknown>()];
      w.t.client.on(SPRINTS(w), () => first.promise);
      w.t.client.on(OTHER, () => second.promise);
      const open = renderHook(({ board }: { readonly board: string }) => useOpenSprints(w.t.org, board), {
        wrapper,
        initialProps: { board: BOARD },
      });
      open.rerender({ board: other });
      // the first board answers late: the page still waits for the chosen one
      await act(async () => {
        if (end === 'answered') first.resolve({ sprints: [sprintBody(S1, 1, 'active')], next_before: null, total: 1 });
        else first.reject(new HubError('unavailable', 503));
      });
      expect(open.result.current).toEqual({ sprints: null, error: null });
      await act(async () => second.resolve({ sprints: [], next_before: null, total: 0 }));
      expect(open.result.current).toEqual({ sprints: [], error: null });
      open.unmount();
    }
  });
});
