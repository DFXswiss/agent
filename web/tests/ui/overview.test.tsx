// U-WEB-ui-tasks (overview, KOR-32): the task overview of an organization in jsdom against the core test world – the
// readable workgroups only (an unreadable one is never requested nor offered), the merged rows with their workgroup,
// the filters (state, workgroup, title search), "All tasks | My tasks" (the hub's filter `mine=1`, its status counters
// and order in view, the address `?mine=1`), the empty states, errors with retry, "Load more", and the
// fallback when the chosen workgroup is no longer readable. The Playwright spec runs the same screen against the hub.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { record as attention } from '../core/attention/rows';
import { idOf } from '../core/log/world';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';

function mount(t: TaskWorld, locale: 'en' | 'de' = 'en', query = '') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/tasks', element: <OverviewScreen /> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [`/o/${t.org}/tasks${query}`] },
  );
  const app = { store: t.store, tasks: t.context } as never;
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

/** A member (Bob) of Ada's org: the default workgroup, "Research" (read), "Secret" (no access), "Old" (archived). */
async function world() {
  const t = await taskWorld({ member: true });
  const [research, secret, old] = [await idOf('research'), await idOf('secret'), await idOf('old')];
  const before = t.world.log!;
  await t.world.batch(t.ada, [
    { type: 'wg_create', wg: research, epoch: 1 },
    { type: 'grant', subject: t.me.id, wg: research, access: 'read' },
    { type: 'wg_create', wg: secret, epoch: 1 },
    { type: 'wg_create', wg: old, epoch: 1 },
    { type: 'grant', subject: t.me.id, wg: old, access: 'read' },
  ]);
  await t.world.batch(t.ada, [{ type: 'wg_archive', wg: old }]);
  setLog(t.store, t.org, t.world.log!);
  putEvents(t.store, t.org, [
    event(t, t.org, 1, { kind: 'wg.profile', wg: t.wg, author: t.ada.id }, { name: 'Default' }),
    event(t, t.org, 2, { kind: 'wg.profile', wg: research, author: t.ada.id }, { name: 'Research' }),
    event(t, t.org, 3, { kind: 'wg.profile', wg: secret, author: t.ada.id }, { name: 'Secret' }),
    event(t, t.org, 4, { kind: 'member.profile', ref: t.me.id, author: t.me.id }, { display_name: 'Bob' }),
    event(t, t.org, 5, { kind: 'member.profile', ref: t.ada.id, author: t.ada.id }, { display_name: 'Ada' }),
  ]);
  const titles = (wg: string, items: [string, string, string][]) =>
    putEvents(
      t.store,
      wg,
      items.map(([task, author, title], index) =>
        event(t, wg, index + 1, { kind: 'task.meta', task, author }, { title }),
      ),
    );
  titles(t.wg, [
    ['d1', t.me.id, 'Weekly report'],
    ['d2', t.ada.id, 'Invoice check'],
  ]);
  titles(research, [['r1', t.ada.id, 'Market report']]);
  const pages: Record<string, unknown[]> = {
    [t.wg]: [
      taskRow(t, { task_id: 'd1', last_activity_at: at(5), state: 'working' }),
      taskRow(t, { task_id: 'd2', last_activity_at: at(1) }),
    ],
    [research]: [taskRow(t, { task_id: 'r1', wg_id: research, last_activity_at: at(3) })],
    [old]: [],
  };
  // the hub's "My tasks" (`mine=1`): the tasks it chooses for the reader - here `d1`, and `r1`, which Ada created and
  // assigned to Bob (the hub knows that; no row of the list says whose task it is)
  const own = new Set(['d1', 'r1']);
  for (const [wg, rows] of Object.entries(pages)) {
    t.client.on(`GET /v1/workgroups/${wg}/tasks`, (_body, target) => {
      const asked = new URLSearchParams(target.split('?')[1]);
      const kept = rows.filter((row) => asked.get('mine') !== '1' || own.has((row as { task_id: string }).task_id));
      return { tasks: kept, next_before: null };
    });
  }
  for (const scope of [t.org, t.wg, research, old]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  }
  return { t, research, secret, old, before, own, pages };
}

const titles = () => screen.queryAllByTestId('tasks.row.title').map((node) => node.textContent);
const listed = (t: TaskWorld) => new Set(t.client.calls.map((call) => call.target.split('?')[0]!));

afterEach(() => vi.unstubAllGlobals());

async function boardWorld() {
  const t = await taskWorld();
  const cases = [
    ['wait', 'Waiting task', attention('wait', { overview: 'waiting', situation: 'answer' })],
    ['work', 'Working task', attention('work', { overview: 'working', situation: 'working' })],
    ['idle', 'No agent task', attention('idle', { overview: 'no_agent', situation: 'todo' })],
    [
      'closed',
      'Closed task',
      attention('closed', { category: 'done', reason: 'closed', overview: null, situation: null }),
    ],
  ] as const;
  putEvents(
    t.store,
    t.wg,
    [...cases, ['missing', 'Missing record', null] as const]
      .filter(([task]) => task !== 'idle')
      .map(([task, title], index) =>
        event(t, t.wg, index + 1, { kind: 'task.meta', task, author: t.me.id }, { title }),
      ),
  );
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
    tasks: [
      ...cases.map(([task, _title, rowAttention], index) => ({
        ...taskRow(t, { task_id: task, last_activity_at: at(9 - index) }),
        attention: rowAttention,
      })),
      taskRow(t, { task_id: 'missing', last_activity_at: at(1) }),
    ],
    next_before: null,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
    by_status: { todo: 3, inProgress: 1, completed: 1 },
    by_urgency: { low: 0, normal: 5, high: 0, urgent: 0 },
    by_situation: { answer: 1, person: 0, merge: 0, decision: 0, stuck: 0, paused: 0, result: 0, todo: 1, working: 1 },
    total: 5,
  }));
  for (const scope of [t.org, t.wg]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  }
  return t;
}

describe('task overview', () => {
  it('switches the same loaded rows between the list and the four hub-owned board columns', async () => {
    const t = await boardWorld();
    mount(t);
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(4));
    expect(
      screen
        .getAllByTestId('tasks.board.card')
        .map((card) => card.getAttribute('data-task'))
        .sort(),
    ).toEqual(['closed', 'idle', 'wait', 'work']);
    expect(screen.getAllByTestId('tasks.board.card')[0]).toHaveClass('rounded-lg');
    expect(screen.getAllByTestId('tasks.board.card')[0]).not.toHaveClass('rounded');
    expect(screen.getAllByTestId('tasks.board.card')[0]).toHaveClass('min-w-0');
    expect(within(screen.getAllByTestId('tasks.board.card')[0]!).getByTestId('tasks.row.title')).toHaveClass(
      'min-w-0',
      '[overflow-wrap:anywhere]',
    );
    expect(screen.getAllByTestId('tasks.board.card')[0]!.querySelector('time')?.parentElement).toHaveClass(
      'flex-wrap',
      'min-w-0',
    );
    expect(screen.getAllByTestId('tasks.board.card')[0]!.getAttribute('href')).toContain('?tab=details');
    fireEvent.focus(screen.getAllByTestId('tasks.board.card')[0]!);
    fireEvent.focus(screen.getByRole('group', { name: 'Board column' }).getElementsByTagName('button')[0]!);
    for (const column of ['waiting', 'working', 'no_agent', 'closed']) {
      expect(
        within(screen.getByTestId(`tasks.board.column.${column}`)).getAllByTestId('tasks.board.card'),
      ).toHaveLength(1);
    }
    expect(screen.queryByText('Missing record')).toBeNull();
    expect(screen.queryByTestId('tasks.list')).toBeNull();
    expect(screen.queryByTestId('tickets.filter.overview')).toBeNull();
    expect(screen.getByRole('group', { name: 'View' })).toBeInTheDocument();
    expect(screen.getByTestId('tasks.mode.board')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    expect(screen.getByTestId('tasks.list')).toBeInTheDocument();
    expect(screen.getAllByTestId('tasks.row')).toHaveLength(5);
    const first = screen.getAllByTestId('tasks.row')[0]!;
    expect(within(first).getByLabelText(/^Workgroup:/)).toBeInTheDocument();
    expect(within(first).getByLabelText(/^Status:/)).toBeInTheDocument();
    expect(within(first).getByLabelText(/^Owner:/)).toBeInTheDocument();
    expect(within(first).getByLabelText(/^Last activity:/)).toBeInTheDocument();
    for (const heading of ['Title', 'Workgroup', 'Status', 'Owner', 'Last activity']) {
      expect(screen.getAllByText(heading).length).toBeGreaterThan(0);
    }
    const status = screen.getByTestId('tickets.filter.overview');
    expect(screen.getAllByTestId('tickets.filter.overview')).toHaveLength(1);
    await waitFor(() => expect(within(status).getByRole('option', { name: 'Running (1)' })).toBeInTheDocument());
    expect(within(status).getByRole('option', { name: 'Waiting for an answer (1)' })).toBeInTheDocument();
  });

  it('keeps a list situation choice while the board requests and shows every overview column', async () => {
    const t = await boardWorld();
    mount(t);
    await screen.findByTestId('tasks.list');
    fireEvent.change(screen.getByTestId('tickets.filter.overview'), { target: { value: 'answer' } });
    await waitFor(() =>
      expect(
        t.client.calls.some(
          (call) => call.target.startsWith(`/v1/workgroups/${t.wg}/tasks?`) && call.target.includes('situation=answer'),
        ),
      ).toBe(true),
    );
    const beforeBoard = t.client.calls.length;
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(4));
    expect(
      t.client.calls
        .slice(beforeBoard)
        .some((call) => call.target.startsWith(`/v1/workgroups/${t.wg}/tasks`) && !call.target.includes('situation=')),
    ).toBe(true);
    expect(
      t.client.calls
        .slice(beforeBoard)
        .some(
          (call) => call.target.startsWith(`/v1/orgs/${t.org}/tasks/counts`) && !call.target.includes('situation='),
        ),
    ).toBe(true);
    expect(screen.getByTestId('dashboard.count.overview.answer')).toBeDisabled();
    expect(screen.getByTestId('dashboard.count.overview.answer')).toHaveAttribute('aria-pressed', 'false');
    const beforeList = t.client.calls.length;
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    await waitFor(() =>
      expect(
        t.client.calls
          .slice(beforeList)
          .some(
            (call) =>
              call.target.startsWith(`/v1/workgroups/${t.wg}/tasks?`) && call.target.includes('situation=answer'),
          ),
      ).toBe(true),
    );
    expect(screen.getByTestId('tickets.filter.overview')).toHaveValue('answer');
    expect(screen.getByTestId('dashboard.count.overview.answer')).not.toBeDisabled();
    expect(screen.getByTestId('dashboard.count.overview.answer')).toHaveAttribute('aria-pressed', 'true');
  });

  it('shows one chosen board column below md and keeps all four column counts in the chooser', async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({
        matches: false,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    );
    const t = await boardWorld();
    mount(t);
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    await screen.findByTestId('tasks.board.column.waiting');
    expect(screen.getByRole('group', { name: 'Board column' })).toHaveClass('auto-cols-fr', 'grid-flow-col');
    expect(screen.queryByTestId('tasks.board.column.working')).toBeNull();
    const noAgent = screen.getByRole('button', { name: 'No agent (1)' });
    expect(noAgent).toHaveAttribute('aria-pressed', 'false');
    expect(noAgent).toHaveClass('bg-white', 'px-1', 'text-xs');
    fireEvent.click(noAgent);
    expect(noAgent).toHaveAttribute('aria-pressed', 'true');
    expect(noAgent).toHaveClass('bg-blue-700');
    expect(screen.getByTestId('tasks.board.column.no_agent')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.board.column.waiting')).toBeNull();
  });

  it('keeps list paging below the board', async () => {
    const t = await boardWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) =>
      target.includes('before=')
        ? {
            tasks: [
              {
                ...taskRow(t, { task_id: 'work', last_activity_at: at(8) }),
                attention: attention('work', { overview: 'working', situation: 'working' }),
              },
            ],
            next_before: null,
          }
        : {
            tasks: [
              {
                ...taskRow(t, { task_id: 'wait', last_activity_at: at(9) }),
                attention: attention('wait', { overview: 'waiting', situation: 'answer' }),
              },
            ],
            next_before: 'older',
          },
    );
    mount(t);
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    await screen.findByTestId('tasks.more');
    expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(1);
    expect(screen.getByTestId('tasks.board.empty.working')).toHaveTextContent('No tasks in this column');
    fireEvent.click(screen.getByTestId('tasks.more'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(2));
    expect(screen.queryByTestId('tasks.more')).toBeNull();
  });

  it('keeps one overview list row within its element budget', async () => {
    const t = await boardWorld();
    mount(t);
    const rows = await screen.findAllByTestId('tasks.row');
    expect(rows[0]!.getElementsByTagName('*').length).toBeLessThanOrEqual(24);
  });

  it('estimates an overview phone card at its rendered height while keeping the desktop row estimate', async () => {
    const t = await boardWorld();
    mount(t);
    const rows = await screen.findAllByTestId('tasks.row');
    expect(rows[0]!.className).toContain('[contain-intrinsic-size:auto_21rem]');
    expect(rows[0]!.className).toContain('md:[contain-intrinsic-size:auto_4rem]');
  });

  it('toggles capture in the page head and keeps every filter in one collapsible place', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    t.client.on('POST /v1/tasks', (body) => ({
      task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
      session: null,
      events: [],
    }));
    mount(t);
    await screen.findByTestId('tasks.empty');
    const capture = screen.getByTestId('tickets.capture.open');
    expect(capture).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('tickets.capture')).toBeNull();
    fireEvent.click(capture);
    const openedForm = screen.getByTestId('tickets.capture');
    expect(capture).toHaveAttribute('aria-expanded', 'true');
    expect(openedForm).toHaveAttribute('id', capture.getAttribute('aria-controls'));
    expect(openedForm).toBeVisible();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Captured task' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    expect(capture).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('tickets.capture')).toBeNull();
    fireEvent.click(capture);
    const reopenedForm = screen.getByTestId('tickets.capture');
    await waitFor(() => expect(screen.queryByTestId('tickets.capture.done')).toBeNull());
    expect(capture).toHaveAttribute('aria-expanded', 'true');
    expect(reopenedForm).toBeVisible();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(capture).toHaveAttribute('aria-expanded', 'false');
    const more = screen.getByTestId('tasks.filters.more');
    expect(more).not.toHaveAttribute('open');
    fireEvent.click(within(more).getByText('More filters and figures'));
    expect(more).toHaveAttribute('open');
    for (const id of [
      'tasks.search',
      'tasks.filter.wg',
      'tasks.whose',
      'tasks.filter.situation',
      'tasks.filter',
      'tasks.order',
      'tickets.filter.overview',
      'tickets.filter.status',
      'tickets.filter.urgency',
      'tickets.filter.assignee',
      'tickets.filter.topic',
      'tickets.filter.github-org',
      'tickets.filter.github-repo',
    ])
      expect(screen.getAllByTestId(id)).toHaveLength(1);
  });

  it('merges the readable workgroups newest activity first and never requests the others', async () => {
    const { t, research, secret, old } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report', 'Invoice check']));
    expect(screen.getByTestId('tasks.overview.title')).toHaveTextContent('Tasks');
    expect(screen.getAllByTestId('tasks.row.wg').map((node) => node.textContent)).toEqual([
      'Default',
      'Research',
      'Default',
    ]);
    expect(screen.getAllByTestId('tasks.row.owner').map((node) => node.textContent)).toEqual(['Bob', 'Ada', 'Ada']);
    const listFrame = screen.getByTestId('tasks.table').firstElementChild!;
    expect(listFrame).toHaveClass(
      'md:overflow-hidden',
      'md:rounded-lg',
      'md:border',
      'md:border-gray-200',
      'md:bg-white',
    );
    expect(listFrame).not.toHaveClass('overflow-hidden', 'rounded-lg', 'border', 'border-gray-200', 'bg-white');
    expect(screen.getByTestId('tasks.list')).toHaveClass('flex', 'flex-col', 'gap-2', 'md:block');
    const firstRow = screen.getAllByTestId('tasks.row')[0]!;
    expect(firstRow).toHaveClass('md:border-b', 'md:border-gray-100');
    expect(firstRow).not.toHaveClass('border-b', 'border-gray-100');
    expect(within(firstRow).getByRole('link')).toHaveClass(
      'rounded-lg',
      'border',
      'border-gray-200',
      'bg-white',
      'md:rounded-none',
      'md:border-0',
    );
    const requested = listed(t);
    for (const wg of [t.wg, research, old]) expect(requested).toContain(`/v1/workgroups/${wg}/tasks`);
    expect([...requested].some((target) => target.includes(secret))).toBe(false);
    const options = within(screen.getByTestId('tasks.filter.wg')).getAllByRole('option');
    expect(options.map((node) => node.textContent)).toEqual([
      'All workgroups',
      'Default',
      'Research',
      'Workgroup (archived)',
    ]);
  });

  it('filters by workgroup, "My tasks", title and state, and clears the filters', async () => {
    const { t, research } = await world();
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'REPORT' } });
    expect(titles()).toEqual(['Weekly report', 'Market report']);
    fireEvent.click(screen.getByTestId('tasks.whose.mine'));
    await waitFor(() => expect(screen.getByTestId('tasks.whose.mine')).toHaveAttribute('aria-pressed', 'true'));
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'invoice' } });
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
    expect(screen.getByTestId('tasks.search')).toHaveValue('');
    await waitFor(() => expect(screen.getByTestId('tasks.whose.all')).toHaveAttribute('aria-pressed', 'true'));
    expect(screen.getByTestId('tasks.whose.mine')).toHaveAttribute('aria-pressed', 'false');
    expect(router.state.location.search).toBe('');
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'working' } });
    await waitFor(() =>
      expect(t.client.calls.some((call) => call.target.includes(`${t.wg}/tasks?state=working`))).toBe(true),
    );
  });

  it('falls back to all workgroups when the chosen one is no longer readable', async () => {
    const { t, research, before } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    act(() => setLog(t.store, t.org, before));
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Invoice check']));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
  });

  it('explains how to create a task when there is none, in German too', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    const router = mount(t, 'de');
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    const empty = await screen.findByTestId('tasks.empty');
    expect(empty).toHaveTextContent('Es gibt noch keine Tasks.');
    expect(empty).toHaveTextContent('Öffne „Start“');
    expect(screen.queryByTestId('tasks.board')).toBeNull();
    expect(screen.getAllByTestId('tasks.filter.wg')[0]!.querySelectorAll('option')[1]).toHaveTextContent(
      'Arbeitsgruppe',
    );
    fireEvent.click(screen.getByTestId('tasks.overview.create'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}`));
  });

  it('waits for the verified log and the user, reports a failed list with a retry and loads more', async () => {
    const t = await taskWorld();
    const log = t.world.log!;
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return target.includes('before=')
        ? { tasks: [taskRow(t, { task_id: 'old', last_activity_at: at(0) })], next_before: null }
        : { tasks: [taskRow(t, { task_id: 'new', last_activity_at: at(9) })], next_before: 'next' };
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t);
    expect(screen.getByTestId('tasks.loading')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    act(() => setLog(t.store, t.org, log));
    expect(screen.getByTestId('tasks.loading')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    expect(await screen.findByTestId('tasks.error')).toHaveTextContent(createI18n('en').error('unavailable').title);
    expect(screen.queryByTestId('tasks.empty')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByText('Try again'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(1));
    expect(screen.getByTestId('tasks.row.wg')).toHaveTextContent('Workgroup');
    fireEvent.click(screen.getByTestId('tasks.more'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    expect(screen.queryByTestId('tasks.more')).toBeNull();
  });

  it('loads older pages on its own (bounded) while the title search finds too few rows', async () => {
    const t = await taskWorld();
    const pages: string[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      pages.push(target);
      return target.includes('before=')
        ? { tasks: [taskRow(t, { task_id: 'old', last_activity_at: at(0) })], next_before: null }
        : { tasks: [taskRow(t, { task_id: 'new', last_activity_at: at(9) })], next_before: 'next' };
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    putEvents(t.store, t.wg, [
      event(t, t.wg, 1, { kind: 'task.meta', task: 'new', author: t.me.id }, { title: 'Weekly report' }),
      event(t, t.wg, 2, { kind: 'task.meta', task: 'old', author: t.me.id }, { title: 'Hidden invoice' }),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report']));
    expect(pages).toHaveLength(1);
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'invoice' } });
    // no "Load more" click: the match on the next page appears, and the end of the lists ends the loading
    await waitFor(() => expect(titles()).toEqual(['Hidden invoice']));
    expect(pages).toHaveLength(2);
    expect(screen.queryByTestId('tasks.more')).toBeNull();
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'nothing' } });
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    expect(screen.queryByTestId('tasks.list-loading')).toBeNull();
  });

  it('shows the tasks of a counter of the situation view, chosen by the address or the filter', async () => {
    const { t } = await world();
    const asked: URLSearchParams[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
      const params = new URLSearchParams(target.split('?')[1]);
      asked.push(params);
      return params.get('category') === 'needs_decision'
        ? {
            items: [{ task: taskRow(t, { task_id: 'd1' }), attention: attention('d1', { waits_for: t.me.id }) }],
            next_before: null,
          }
        : { items: [], next_before: null };
    });
    const router = mount(t, 'en', '?situation=mine');
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(screen.getByTestId('attention.group.needs_decision')).toHaveTextContent('Waiting for me');
    expect(within(screen.getByTestId('attention.item')).getByTestId('tasks.row.title')).toHaveTextContent(
      'Weekly report',
    );
    // "Waiting for me" asks for the decisions of the user's own tasks; the other filters give way to the situation
    expect(asked[0]!.get('mine')).toBe('1');
    expect(asked[0]!.get('since')).toBeNull();
    expect(screen.getByTestId('tasks.filter.situation')).toHaveValue('mine');
    expect(screen.queryByTestId('tasks.search')).toBeNull();
    expect(screen.queryByTestId('tasks.table')).toBeNull();
    expect(screen.queryByTestId('tasks.mode')).toBeNull();
    // "Finished today": the tasks closed since local midnight (HOT-53), with its own empty text
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: 'done' } });
    expect(await screen.findByTestId('attention.empty')).toHaveTextContent('Nothing finished today.');
    expect(router.state.location.search).toBe('?situation=done');
    const done = asked.at(-1)!;
    expect([done.get('situation'), done.get('mine')]).toEqual(['closed', null]);
    expect(new Date(done.get('since')!).getHours()).toBe(0);
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: 'blocked' } });
    expect(await screen.findByTestId('attention.group.blocked')).toHaveTextContent('Stuck');
    expect(asked.at(-1)!.get('category')).toBe('blocked');
    // "All tasks" returns to the full list
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(router.state.location.search).toBe('');
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: 'working' } });
    expect(await screen.findByTestId('attention.group.working')).toHaveTextContent('Running');
    expect(router.state.location.search).toBe('?situation=working');
  });

  it('ignores an unknown situation in the address, in German too', async () => {
    const { t } = await world();
    mount(t, 'de', '?situation=later');
    await waitFor(() => expect(titles()).toHaveLength(3));
    const select = screen.getByTestId('tasks.filter.situation');
    expect(select).toHaveValue('');
    expect(
      within(select)
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['Alle Tasks', 'Wartet auf mich', 'Steckt fest', 'Läuft', 'Heute fertig']);
    expect(t.client.calls.some((call) => call.target.includes('/attention'))).toBe(false);
  });

  it('shows "Loading…" until every first page answered', async () => {
    const t = await taskWorld();
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => new Promise((resolve) => (answer = resolve)));
    mount(t);
    expect(await screen.findByTestId('tasks.list-loading')).toBeInTheDocument();
    expect(screen.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'true');
    await act(async () => answer({ tasks: [], next_before: null }));
    await waitFor(() => expect(screen.queryByTestId('tasks.list-loading')).toBeNull());
  });
});

describe('"My tasks" of the task overview', () => {
  /** The world with the hub's counters: of every task, and of the reader's own (`mine=1`). */
  async function ownWorld() {
    const found = await world();
    const counted: string[] = [];
    found.t.client.on(`GET /v1/orgs/${found.t.org}/tasks/counts`, (_body, target) => {
      counted.push(target.split('?')[1] ?? '');
      const mine = new URLSearchParams(target.split('?')[1]).get('mine') === '1';
      return {
        by_status: mine ? { todo: 1, inProgress: 1, completed: 0 } : { todo: 2, inProgress: 1, completed: 4 },
        by_urgency: { low: 0, normal: mine ? 2 : 7, high: 0, urgent: 0 },
        by_situation: {
          answer: 0,
          person: 0,
          merge: 0,
          decision: 0,
          stuck: 0,
          paused: 0,
          result: 0,
          todo: 1,
          working: 1,
        },
        total: mine ? 2 : 7,
      };
    });
    return { ...found, counted };
  }
  const lists = (t: TaskWorld, wg: string) =>
    t.client.calls
      .filter((call) => call.target.startsWith(`/v1/workgroups/${wg}/tasks`))
      .map((call) => {
        // the filters and the order of the request, sorted by name (the page size left out)
        const asked = new URLSearchParams(call.target.split('?')[1]);
        asked.delete('limit');
        asked.sort();
        return asked.toString();
      });

  it('is one switch, pressed or not, in place of the checkbox, and opens calm', async () => {
    const { t } = await ownWorld();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const group = screen.getByRole('group', { name: 'Whose tasks' });
    expect(within(group).getAllByRole('button')).toHaveLength(2);
    const [all, mine] = [screen.getByTestId('tasks.whose.all'), screen.getByTestId('tasks.whose.mine')];
    expect([all.textContent, mine.textContent]).toEqual(['All tasks', 'My tasks']);
    expect([all.getAttribute('aria-pressed'), mine.getAttribute('aria-pressed')]).toEqual(['true', 'false']);
    // at least 44 px high, a real button (keyboard operable by itself)
    expect(mine).toHaveClass('min-h-11');
    expect(mine).toHaveAttribute('type', 'button');
    // the checkbox is gone, and nothing of "My tasks" shows until it is chosen: the status stays in the closed card
    expect(screen.queryByTestId('tasks.filter.mine')).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByTestId('tasks.mine')).toBeNull();
    expect(screen.queryByTestId('dashboard.counts.own')).toBeNull();
    const more = screen.getByTestId('tasks.filters.more');
    expect(more).not.toHaveAttribute('open');
    expect(within(more).getByTestId('dashboard.counts.status')).toBeInTheDocument();
    expect(within(more).getByTestId('tasks.order')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
  });

  it('asks the hub for the tasks of the reader, complete, and counts the same set', async () => {
    const { t, research, old, counted } = await ownWorld();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    await waitFor(() => expect(counted.at(-1)).toBe(''));
    fireEvent.click(screen.getByTestId('tasks.whose.mine'));
    // the hub lists them: the task Bob created and the one Ada assigned to him - no row says that, no scan finds it
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    for (const wg of [t.wg, research, old]) expect(lists(t, wg).at(-1)).toBe('mine=1&order=activity');
    // the request names no person
    expect(t.client.calls.some((call) => call.target.includes(t.me.id))).toBe(false);
    // nothing is searched in the browser: no bounded scan and no "Search further"
    expect(screen.queryByTestId('tasks.search.status')).toBeNull();
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    // the counters count the same set, and the status is in view at once
    await waitFor(() => expect(counted.at(-1)).toBe('mine=1'));
    const own = screen.getByTestId('dashboard.counts.own');
    await waitFor(() =>
      expect(within(own).getByTestId('dashboard.count.status.todo')).toHaveAttribute('data-count', '1'),
    );
    expect(within(own).getByTestId('dashboard.count.status.inProgress')).toHaveTextContent('Begun1');
    expect(within(own).getByTestId('dashboard.count.status.completed')).toHaveAttribute('data-count', '0');
    expect(within(own).getByRole('group', { name: 'Tasks by status' })).toBeInTheDocument();
    // only the status and the order moved into view; each stands once on the page, the rest stays in the closed card
    const more = screen.getByTestId('tasks.filters.more');
    expect(more).not.toHaveAttribute('open');
    expect(screen.getAllByTestId('dashboard.counts.status')).toHaveLength(1);
    expect(within(more).queryByTestId('dashboard.counts.status')).toBeNull();
    expect(screen.getAllByTestId('tasks.order')).toHaveLength(1);
    expect(within(screen.getByTestId('tasks.mine')).getByTestId('tasks.order')).toBeInTheDocument();
    expect(within(more).getByTestId('dashboard.counts.urgency')).toBeInTheDocument();
    expect(within(more).getByTestId('dashboard.counts.overview')).toBeInTheDocument();
    expect(within(more).getByTestId('dashboard.counts.total')).toHaveAttribute('data-count', '2');
    expect(within(more).getByTestId('tickets.filter.assignee')).toBeInTheDocument();
    expect(within(screen.getByTestId('tasks.mine')).queryByTestId('dashboard.counts.total')).toBeNull();
    // one click on a status filters by it at the hub, a second one clears it; the order goes to the hub as well
    fireEvent.click(within(own).getByTestId('dashboard.count.status.todo'));
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('mine=1&order=activity&status=todo'));
    expect(within(own).getByTestId('dashboard.count.status.todo')).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(counted.at(-1)).toBe('status=todo&mine=1'));
    fireEvent.click(within(own).getByTestId('dashboard.count.status.todo'));
    fireEvent.change(screen.getByTestId('tasks.order'), { target: { value: 'urgency' } });
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('mine=1&order=urgency'));
    // back to everyone's tasks: the status and the order return to the closed card
    fireEvent.click(screen.getByTestId('tasks.whose.all'));
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.queryByTestId('tasks.mine')).toBeNull();
    expect(within(more).getByTestId('dashboard.counts.status')).toBeInTheDocument();
    expect(within(more).getByTestId('tasks.order')).toHaveValue('urgency');
    await waitFor(() => expect(counted.at(-1)).toBe(''));
  });

  it('is the same switch in the list, the table and the board', async () => {
    const { t } = await ownWorld();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.click(screen.getByTestId('tasks.whose.mine'));
    await waitFor(() => expect(titles()).toHaveLength(2));
    for (const mode of ['board', 'table', 'list'] as const) {
      fireEvent.click(screen.getByTestId(`tasks.mode.${mode}`));
      await waitFor(() => expect(screen.getByTestId('tasks.overview')).toHaveAttribute('data-mode', mode));
      expect(screen.getAllByTestId('tasks.whose')).toHaveLength(1);
      expect(screen.getByTestId('tasks.whose.mine')).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getAllByTestId('dashboard.counts.status')).toHaveLength(1);
      // the table orders by its sort: no order beside it there
      expect(screen.queryAllByTestId('tasks.order')).toHaveLength(mode === 'table' ? 0 : 1);
      // every list the mode loads is the hub's "My tasks"
      await waitFor(() => expect(lists(t, t.wg).at(-1)).toContain('mine=1'));
    }
    expect(lists(t, t.wg).filter((query) => !query.includes('mine=1'))).toHaveLength(1);
  });

  it('takes no row of a live frame into "My tasks" and asks the hub again, in the list and in the table', async () => {
    const { t, own, pages } = await ownWorld();
    mount(t, 'en', '?mine=1');
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    const asked = lists(t, t.wg).length;
    // Ada assigns her task to Bob: the frame names the person, whose task it is only the hub says
    const assigned = { ...taskRow(t, { task_id: 'd2', last_activity_at: at(8) }), assignee_id: t.me.id } as TaskRow;
    pages[t.wg] = [assigned, pages[t.wg]![0]];
    own.add('d2');
    act(() => putTasks(t.store, [assigned]));
    await waitFor(() => expect(titles()).toEqual(['Invoice check', 'Weekly report', 'Market report']));
    expect(lists(t, t.wg).length).toBeGreaterThan(asked);
    expect(lists(t, t.wg).at(-1)).toBe('mine=1&order=activity');
    // the table follows the same way: the person is taken away again, and the hub's list no longer holds the task
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(3));
    const released = { ...assigned, assignee_id: null, last_activity_at: at(9) } as TaskRow;
    pages[t.wg] = [released, pages[t.wg]![1]];
    own.delete('d2');
    act(() => putTasks(t.store, [released]));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    expect(screen.getAllByTestId('table.row').map((row) => row.dataset.task)).not.toContain('d2');
  });

  it('keeps the choice in the address, so a reload and a shared link show it', async () => {
    const { t } = await ownWorld();
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.click(screen.getByTestId('tasks.whose.mine'));
    await waitFor(() => expect(router.state.location.search).toBe('?mine=1'));
    // the switch replaces the entry: "Back" leaves the page instead of undoing a filter
    expect(router.state.historyAction).toBe('REPLACE');
    fireEvent.click(screen.getByTestId('tasks.whose.all'));
    await waitFor(() => expect(router.state.location.search).toBe(''));
  });

  it('opens with "My tasks" from the address, in German too, and ignores another value', async () => {
    const first = await ownWorld();
    mount(first.t, 'de', '?mine=1');
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    expect(screen.getByRole('group', { name: 'Wessen Tasks' })).toBeInTheDocument();
    expect(screen.getByTestId('tasks.whose.mine')).toHaveTextContent('Meine Tasks');
    expect(screen.getByTestId('tasks.whose.all')).toHaveTextContent('Alle Tasks');
    expect(screen.getByTestId('tasks.whose.mine')).toHaveAttribute('aria-pressed', 'true');
    expect(new Set(lists(first.t, first.t.wg))).toEqual(new Set(['mine=1&order=activity']));
    expect(screen.getByTestId('dashboard.counts.own')).toBeInTheDocument();
  });

  it('ignores a value of the address that is neither on nor off', async () => {
    const { t } = await ownWorld();
    mount(t, 'en', `?mine=${t.ada.id}`);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.getByTestId('tasks.whose.all')).toHaveAttribute('aria-pressed', 'true');
    expect(new Set(lists(t, t.wg))).toEqual(new Set(['order=activity']));
  });

  it('says once that the counters could not be loaded, beside the status in view', async () => {
    const { t } = await world();
    mount(t, 'en', '?mine=1');
    await waitFor(() => expect(titles()).toHaveLength(2));
    const own = screen.getByTestId('dashboard.counts.own');
    expect(await within(own).findByTestId('dashboard.counts.error')).toHaveTextContent(
      'The counts could not be loaded.',
    );
    expect(screen.getAllByTestId('dashboard.counts.error')).toHaveLength(1);
    expect(within(own).getByTestId('dashboard.count.status.todo')).toHaveTextContent('To do–');
  });
});
