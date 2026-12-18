// U-WEB-ui-tasks (overview, KOR-32): the task overview of an organization in jsdom against the core test world – the
// readable workgroups only (an unreadable one is never requested nor offered), the merged rows with their workgroup,
// the filters (state, workgroup, title search), "All tasks | My tasks" (the hub's filter `mine=1`, its status counters
// and order in view, the address `?mine=1`), the empty states, errors with retry, "Load more", and the
// fallback when the chosen workgroup is no longer readable. The Playwright spec runs the same screen against the hub.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
import { appStandIn } from './app-stand-in';

/** The full list (`/o/:org/tasks/all`); by default with "More filters" opened by the address (`?filters=1`). */
function mount(t: TaskWorld, locale: 'en' | 'de' = 'en', query = '?filters=1') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/tasks/all', element: <OverviewScreen /> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [`/o/${t.org}/tasks/all${query}`] },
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

/** A select of the calm filter bar: the situation or "My tasks". */
const barSelect = (key: 'situation' | 'mine' | 'work_state') =>
  document.querySelector<HTMLSelectElement>(`[data-testid="calm.filter.select"][data-key="${key}"]`);

const titles = () => screen.queryAllByTestId('tasks.row.title').map((node) => node.textContent);
const listed = (t: TaskWorld) => new Set(t.client.calls.map((call) => call.target.split('?')[0]!));

afterEach(() => vi.unstubAllGlobals());

async function boardWorld() {
  const t = await taskWorld();
  const cases = [
    ['wait', 'Waiting task', attention('wait', { overview: 'waiting', situation: 'answer', work_state: 'waiting' })],
    ['work', 'Working task', attention('work', { overview: 'working', situation: 'working', work_state: 'working' })],
    ['idle', 'No agent task', attention('idle', { overview: 'no_agent', situation: 'todo', work_state: 'noagent' })],
    [
      'closed',
      'Closed task',
      attention('closed', {
        category: 'done',
        reason: 'closed',
        overview: null,
        situation: null,
        work_state: 'done',
      }),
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
    // the last activity of a card (C7): its exact time on a press, below the card's link and never inside it
    const firstCard = screen.getAllByTestId('tasks.board.card')[0]!;
    expect(firstCard.querySelector('time, button')).toBeNull();
    const cardTime = within(firstCard.parentElement!).getByTestId('tasks.board.card.activity');
    expect(firstCard.parentElement).toHaveAttribute('role', 'listitem');
    expect(firstCard.parentElement).toHaveClass('rounded-lg', 'border', 'bg-white');
    expect(cardTime.closest('a')).toBeNull();
    const cardToggle = within(cardTime).getByTestId('tasks.board.card.activity.toggle');
    expect(cardToggle).toHaveClass('min-h-11', 'min-w-11');
    expect(within(cardTime).getByTestId('tasks.board.card.activity.exact')).toBeEmptyDOMElement();
    fireEvent.click(cardToggle);
    expect(within(cardTime).getByTestId('tasks.board.card.activity.exact')).not.toBeEmptyDOMElement();
    fireEvent.click(cardToggle);
    expect(screen.getAllByTestId('tasks.board.card')[0]!.getAttribute('href')).toContain('?tab=details');
    fireEvent.focus(screen.getAllByTestId('tasks.board.card')[0]!);
    fireEvent.focus(screen.getByRole('group', { name: 'Board column' }).getElementsByTagName('button')[0]!);
    for (const column of ['waiting', 'working', 'noagent', 'done']) {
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
    // each cell carries the name of its column (the card table's head)
    for (const [column, label] of [
      ['workgroup', 'Workgroup'],
      ['status', 'Status'],
      ['owner', 'Owner'],
    ])
      expect(first.querySelector(`[data-column="${column}"]`)).toHaveAttribute('data-label', label);
    // the last activity is a control of its own: its cell carries the label of its column, its button the time
    expect(within(first).getByTestId('tasks.row.activity').closest('td')).toHaveAttribute(
      'data-label',
      'Last activity',
    );
    expect(within(first).getByRole('button', { name: /show the exact time$/ })).toBeInTheDocument();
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
    const noAgent = screen.getByRole('button', { name: 'No agent' });
    expect(noAgent).toHaveAttribute('aria-pressed', 'false');
    expect(noAgent).toHaveClass('bg-white', 'px-1', 'text-xs');
    fireEvent.click(noAgent);
    expect(noAgent).toHaveAttribute('aria-pressed', 'true');
    expect(noAgent).toHaveClass('bg-blue-700');
    expect(screen.getByTestId('tasks.board.column.noagent')).toBeInTheDocument();
    expect(screen.getByTestId('tasks.board.count.noagent')).toHaveTextContent('1');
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
                attention: attention('work', { overview: 'working', situation: 'working', work_state: 'working' }),
              },
            ],
            next_before: null,
          }
        : {
            tasks: [
              {
                ...taskRow(t, { task_id: 'wait', last_activity_at: at(9) }),
                attention: attention('wait', { overview: 'waiting', situation: 'answer', work_state: 'waiting' }),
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
    // the card table's row: five cells, the title's link and facts, the ring of the state, the time's control
    expect(rows[0]!.getElementsByTagName('*').length).toBeLessThanOrEqual(32);
  });

  it('shows the list as the card table: sortable heads, two lines on a phone, the state as ring and word', async () => {
    const t = await boardWorld();
    mount(t);
    const rows = await screen.findAllByTestId('tasks.row');
    expect(screen.getByTestId('tasks.card-table')).toHaveAttribute('data-layout', 'card');
    // every head orders the shown rows: a click by the column, a second one the other way round
    const titleSort = screen
      .getAllByTestId('tasks.card-table.sort')
      .find((button) => button.dataset.column === 'title')!;
    fireEvent.click(titleSort);
    expect(titleSort.closest('th')).toHaveAttribute('aria-sort', 'ascending');
    const sorted = () => screen.getAllByTestId('tasks.row.title').map((node) => node.textContent);
    expect(sorted().slice(0, 3)).toEqual(['Closed task', 'Missing record', 'Waiting task']);
    fireEvent.click(titleSort);
    expect(titleSort.closest('th')).toHaveAttribute('aria-sort', 'descending');
    expect(sorted()[0]).toBe('Working task');
    // the state in the five words of the design with its ring: the hub's, nothing where the hub names none
    const state = (task: string) =>
      screen
        .getAllByTestId('tasks.row')
        .find((row) => row.dataset.task === task)!
        .querySelector('[data-testid="tasks.row.state"]')!;
    expect(state('wait')).toHaveTextContent(/^Waiting$/);
    expect(state('wait').querySelector('svg')).toHaveAttribute('data-ring', 'wait');
    expect(state('closed')).toHaveTextContent(/^Finished$/);
    expect(state('missing')).toHaveTextContent(/^$/);
    // on a phone the workgroup and the owner are left out, never the state or the time
    expect(rows[0]!.querySelector('[data-column="workgroup"]')).toHaveClass('hidden', 'md:table-cell');
    expect(rows[0]!.querySelector('[data-column="status"]')).not.toHaveClass('hidden');
  });

  it('toggles capture in the page head and keeps every filter in one collapsible place', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    t.client.on('POST /v1/tasks', (body) => ({
      task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
      session: null,
      events: [],
    }));
    const router = mount(t, 'en', '');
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
    // the page has one filter bar with three visible controls (C5): the search, the situation and "More filters"
    expect(screen.getAllByTestId('calm.filter')).toHaveLength(1);
    const bar = screen.getByTestId('calm.filter');
    expect(within(bar).getAllByTestId('calm.filter.select')).toEqual([barSelect('situation')]);
    const more = screen.getByTestId('calm.filter.more');
    expect(more).toHaveTextContent(/^More filters$/);
    expect(more).toHaveAttribute('aria-haspopup', 'dialog');
    expect(screen.queryByTestId('calm.filter.sheet')).toBeNull();
    expect(barSelect('mine')).toBeNull();
    expect(screen.queryByTestId('tasks.filter.wg')).toBeNull();
    fireEvent.click(more);
    // every other filter stands in the sheet of "More filters": "My tasks" as a filter of the bar, the others with
    // their own controls; the opened sheet is named in the address
    const sheet = screen.getByRole('dialog', { name: 'More filters' });
    expect(sheet).toBe(screen.getByTestId('calm.filter.sheet'));
    expect(router.state.location.search).toBe('?filters=1');
    expect(within(sheet).getAllByTestId('calm.filter.select')).toEqual([barSelect('work_state'), barSelect('mine')]);
    expect(within(sheet).getByTestId('calm.filter.custom')).toContainElement(screen.getByTestId('tasks.filter.wg'));
    expect(screen.getAllByTestId('calm.filter.select')).toHaveLength(3);
    for (const id of [
      'calm.filter.search',
      'tasks.filter.wg',
      'tasks.filter',
      'tasks.overview.sort',
      'tickets.filter.overview',
      'tickets.filter.status',
      'tickets.filter.urgency',
      'tickets.filter.assignee',
      'tickets.filter.topic',
      'tickets.filter.github-org',
      'tickets.filter.github-repo',
    ])
      expect(screen.getAllByTestId(id)).toHaveLength(1);
    // "Done" closes the sheet and takes it out of the address
    fireEvent.click(screen.getByTestId('calm.filter.done'));
    expect(screen.queryByTestId('calm.filter.sheet')).toBeNull();
    expect(router.state.location.search).toBe('');
  });

  it('merges the readable workgroups newest activity first and never requests the others', async () => {
    const { t, research, secret, old } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report', 'Invoice check']));
    expect(screen.getByTestId('tasks.overview.title')).toHaveTextContent('All tasks');
    expect(screen.getByTestId('tasks.overview')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByTestId('tasks.overview.back')).toHaveTextContent('Tasks');
    expect(screen.getByTestId('tasks.overview.back')).toHaveAttribute('href', `/o/${t.org}/tasks`);
    expect(screen.getAllByTestId('tasks.row.wg').map((node) => node.textContent)).toEqual([
      'Default',
      'Research',
      'Default',
    ]);
    expect(screen.getAllByTestId('tasks.row.owner').map((node) => node.textContent)).toEqual(['Bob', 'Ada', 'Ada']);
    // the list is the design's card table: one card (radius 12, a 1 px line, the surface) at every width
    expect(screen.getByTestId('tasks.card-table.card')).toHaveClass(
      'rounded-lg',
      'border',
      'border-gray-200',
      'bg-white',
    );
    expect(screen.getByTestId('tasks.card-table')).toHaveAttribute('data-layout', 'card');
    const firstRow = screen.getAllByTestId('tasks.row')[0]!;
    // a phone shows the row in two lines (the title, then the state and the time), from `md` a table row; the title's
    // link covers the whole row (`ROW_HIT`), and the last activity is a control of its own above it
    expect(firstRow).toHaveClass('flex', 'flex-wrap', 'md:table-row');
    const rowLink = within(firstRow).getByTestId('tasks.row.open');
    expect(rowLink).toHaveClass('after:absolute', 'after:inset-0');
    expect(rowLink.getAttribute('href')).toContain('?tab=details');
    expect(within(firstRow).getByTestId('tasks.row.activity').closest('a')).toBeNull();
    expect(within(firstRow).getByTestId('tasks.row.activity').parentElement).toHaveClass('relative', 'z-[1]');
    expect(within(firstRow).getByTestId('tasks.row.activity.toggle').tagName).toBe('BUTTON');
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
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'REPORT' } });
    expect(titles()).toEqual(['Weekly report', 'Market report']);
    // "My tasks" is the hub's filter (`mine=1`): the tasks the reader created or is assigned to, two of the three
    fireEvent.change(barSelect('mine')!, { target: { value: '1' } });
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'invoice' } });
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    // the one line of chips names "My tasks" and the workgroup; the one "Reset" clears every filter of the list
    expect(screen.getAllByTestId('calm.filter.chip').map((node) => node.textContent)).toEqual([
      'Whose tasks: My tasks',
      'Workgroup: Research',
    ]);
    expect(screen.getByTestId('calm.filter.more')).toHaveTextContent(/^More filters \(2 active\)$/);
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
    expect(screen.getByTestId('calm.filter.search')).toHaveValue('');
    expect(barSelect('mine')).toHaveValue('');
    expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    // a filter behind "More filters" alone: its chip removes it, and "Reset" is offered
    const chip = (key: string) => screen.queryAllByTestId('calm.filter.chip').find((node) => node.dataset.key === key);
    expect(screen.getByTestId('calm.filter.more')).toHaveTextContent('1 active');
    expect(screen.getByTestId('calm.filter.reset')).toBeInTheDocument();
    expect(chip('workgroup')).toHaveAccessibleName('Remove the filter Workgroup: Research');
    fireEvent.click(chip('workgroup')!);
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
    expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
    expect(screen.getByTestId('calm.filter.more')).not.toHaveTextContent('active');
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'working' } });
    await waitFor(() =>
      expect(t.client.calls.some((call) => call.target.includes(`${t.wg}/tasks?state=working`))).toBe(true),
    );
    // the state filter is a chip as well; cleared by its chip or by its select
    expect(chip('state')).toHaveTextContent(/^State: Working$/);
    fireEvent.click(chip('state')!);
    expect(screen.getByTestId('tasks.filter')).toHaveValue('');
    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'idle' } });
    expect(chip('state')).toHaveTextContent(/^State: Idle$/);
    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: '' } });
    expect(chip('state')).toBeUndefined();
    expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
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
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'invoice' } });
    // no "Load more" click: the match on the next page appears, and the end of the lists ends the loading
    await waitFor(() => expect(titles()).toEqual(['Hidden invoice']));
    expect(pages).toHaveLength(2);
    expect(screen.queryByTestId('tasks.more')).toBeNull();
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'nothing' } });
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
    expect(barSelect('situation')).toHaveValue('mine');
    // the bar keeps the title search of the situation's list and the situation; "My tasks" and the rest give way
    expect(screen.getByTestId('calm.filter.search')).toBeInTheDocument();
    expect(barSelect('mine')).toBeNull();
    expect(screen.queryByTestId('calm.filter.more')).toBeNull();
    expect(screen.queryByTestId('tasks.table')).toBeNull();
    expect(screen.queryByTestId('tasks.mode')).toBeNull();
    // "Finished today": the tasks closed since local midnight (HOT-53), with its own empty text
    fireEvent.change(barSelect('situation')!, { target: { value: 'done' } });
    expect(await screen.findByTestId('attention.empty')).toHaveTextContent('Nothing finished today.');
    expect(router.state.location.search).toBe('?situation=done');
    const done = asked.at(-1)!;
    expect([done.get('situation'), done.get('mine')]).toEqual(['closed', null]);
    expect(new Date(done.get('since')!).getHours()).toBe(0);
    fireEvent.change(barSelect('situation')!, { target: { value: 'blocked' } });
    expect(await screen.findByTestId('attention.group.blocked')).toHaveTextContent('Stuck');
    expect(asked.at(-1)!.get('category')).toBe('blocked');
    // "All tasks" returns to the full list
    fireEvent.change(barSelect('situation')!, { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(router.state.location.search).toBe('');
    fireEvent.change(barSelect('situation')!, { target: { value: 'working' } });
    expect(await screen.findByTestId('attention.group.working')).toHaveTextContent('Running');
    expect(router.state.location.search).toBe('?situation=working');
    // the bar's search narrows the situation's list by title; "Reset" clears it and returns to all tasks
    fireEvent.change(barSelect('situation')!, { target: { value: 'mine' } });
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'nothing like it' } });
    expect(await screen.findByTestId('attention.none')).toBeInTheDocument();
    expect(screen.queryByTestId('attention.item')).toBeNull();
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'WEEKLY' } });
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(screen.getByTestId('calm.filter.chip')).toHaveTextContent('Situation: Waiting for me');
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(router.state.location.search).toBe('');
    expect(screen.getByTestId('calm.filter.search')).toHaveValue('');
    expect(barSelect('situation')).toHaveValue('');
    // a chip of the bar removes the situation alike
    fireEvent.change(barSelect('situation')!, { target: { value: 'blocked' } });
    fireEvent.click(await screen.findByTestId('calm.filter.chip'));
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(router.state.location.search).toBe('');
  });

  it('opens with what the landing page asked for: a counter as its filter, "Capture task" as the form', async () => {
    const { t } = await world();
    const chips = () => screen.queryAllByTestId('calm.filter.chip').map((node) => [node.dataset.key, node.textContent]);
    // a clicked status counter: the ticket status is set, named as a chip, and sent to the hub
    const counter = mount(t, 'en', '?status=todo');
    await waitFor(() => expect(chips()).toEqual([['status', 'Ticket status: To do']]));
    await waitFor(() => expect(t.client.calls.some((call) => call.target.includes('status=todo'))).toBe(true));
    expect(screen.queryByTestId('calm.filter.sheet')).toBeNull();
    expect(screen.getByTestId('calm.filter.more')).toHaveTextContent('1 active');
    expect(screen.getByTestId('tickets.capture.open')).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
    // the parameter is the state of the filter, both ways: another choice replaces it, the chip removes it
    fireEvent.change(screen.getByTestId('tickets.filter.status'), { target: { value: 'inProgress' } });
    expect(counter.state.location.search).toBe('?status=inProgress&filters=1');
    fireEvent.click(screen.getByTestId('calm.filter.chip'));
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('');
    expect(chips()).toEqual([]);
    expect(counter.state.location.search).toBe('?filters=1');
    cleanup();
    // the urgent counter, and "Capture task" of the landing page
    const captured = mount(t, 'en', '?urgency=urgent&capture=1');
    await waitFor(() => expect(chips()).toEqual([['urgency', 'Urgency: Urgent']]));
    expect(screen.getByTestId('tickets.capture.open')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('tickets.capture')).toBeVisible();
    // closing the form removes its parameter, opening it sets it again: by its button and by "Cancel"
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.getByTestId('tickets.capture.open')).toHaveAttribute('aria-expanded', 'false');
    expect(captured.state.location.search).toBe('?urgency=urgent');
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(captured.state.location.search).toBe('?urgency=urgent&capture=1');
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(captured.state.location.search).toBe('?urgency=urgent');
    fireEvent.click(screen.getByTestId('calm.filter.chip'));
    expect(captured.state.location.search).toBe('');
    cleanup();
    // values the address cannot name are ignored
    mount(t, 'en', '?status=later&urgency=soon&capture=yes');
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(chips()).toEqual([]);
    expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
    expect(screen.getByTestId('tickets.capture.open')).toHaveAttribute('aria-expanded', 'false');
    expect(t.client.calls.some((call) => call.target.includes('status=later'))).toBe(false);
  });

  it('keeps every filter and the order in the address, so a reload restores the list', async () => {
    const { t, research } = await world();
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const set = (id: string, value: string) => fireEvent.change(screen.getByTestId(id), { target: { value } });
    set('calm.filter.search', 'report');
    fireEvent.change(barSelect('mine')!, { target: { value: '1' } });
    set('tasks.filter.wg', research);
    set('tasks.filter', 'idle');
    set('tickets.filter.overview', 'todo');
    set('tickets.filter.status', 'todo');
    set('tickets.filter.urgency', 'high');
    set('tickets.filter.assignee', 'none');
    set('tickets.filter.topic', 'none');
    set('tasks.overview.sort', 'urgency');
    // a sealed free text stays out of the address
    set('tickets.filter.github-org', 'acme');
    const query = () => Object.fromEntries(new URLSearchParams(router.state.location.search));
    const filters = {
      mine: '1',
      wg: research,
      state: 'idle',
      overview: 'todo',
      status: 'todo',
      urgency: 'high',
      assignee: 'none',
      topic: 'none',
      sort: 'urgency',
    };
    expect(query()).toEqual({ filters: '1', ...filters });
    expect(router.state.location.hash).toBe('#q=report');
    expect(router.state.historyAction).toBe('REPLACE');
    const address = `${router.state.location.search}${router.state.location.hash}`;
    cleanup();
    // the same address again: every control shows its value, and the hub is asked with the same filters
    mount(t, 'en', address);
    await waitFor(() => expect(screen.getByTestId('calm.filter.search')).toHaveValue('report'));
    expect(barSelect('mine')).toHaveValue('1');
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue(research);
    expect(screen.getByTestId('tasks.filter')).toHaveValue('idle');
    expect(screen.getByTestId('tickets.filter.overview')).toHaveValue('todo');
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('high');
    expect(screen.getByTestId('tickets.filter.assignee')).toHaveValue('none');
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue('none');
    expect(screen.getByTestId('tasks.overview.sort')).toHaveValue('urgency');
    expect(screen.getByTestId('tickets.filter.github-org')).toHaveValue('');
    // every filter is a chip of the one bar: its own ("My tasks") first, then the ones with controls of their own
    expect(screen.getAllByTestId('calm.filter.chip').map((node) => node.dataset.key)).toEqual([
      'mine',
      'workgroup',
      'state',
      'overview',
      'status',
      'urgency',
      'assignee',
      'topic',
    ]);
    await waitFor(() =>
      expect(
        t.client.calls.some((call) =>
          call.target.includes(
            `${research}/tasks?state=idle&status=todo&urgency=high&assignee=none&topic=none&situation=todo`,
          ),
        ),
      ).toBe(true),
    );
  });

  it('ignores an unknown situation in the address, in German too', async () => {
    const { t } = await world();
    mount(t, 'de', '?situation=later');
    await waitFor(() => expect(titles()).toHaveLength(3));
    const select = barSelect('situation')!;
    expect(select).toHaveValue('');
    expect(
      within(select)
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['Alle', 'Wartet auf mich', 'Steckt fest', 'Läuft', 'Heute fertig']);
    expect(screen.getByTestId('tasks.overview.title')).toHaveTextContent('Alle Tasks');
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

  const chipKeys = () => screen.queryAllByTestId('calm.filter.chip').map((node) => node.dataset.key);
  const choose = (value: '' | '1') => fireEvent.change(barSelect('mine')!, { target: { value } });

  it('is a filter of the bar, the first one behind "More filters", in place of the checkbox, and opens calm', async () => {
    const { t } = await ownWorld();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const sheet = screen.getByTestId('calm.filter.sheet');
    const mine = barSelect('mine')!;
    // behind "More filters" the task state first (the five words of the design), then "My tasks"
    expect(within(sheet).getAllByTestId('calm.filter.select')[0]).toBe(barSelect('work_state'));
    expect(within(sheet).getAllByTestId('calm.filter.select')[1]).toBe(mine);
    expect(screen.getByLabelText('Whose tasks')).toBe(mine);
    expect([...mine.options].map((option) => option.textContent)).toEqual(['All', 'My tasks']);
    expect(mine).toHaveValue('');
    // at least 44 px high, a native control (keyboard operable by itself)
    expect(mine).toHaveClass('min-h-11');
    // the checkbox is gone and there is one "My tasks" on the page: no switch and no row of figures of its own
    for (const gone of ['tasks.filter.mine', 'tasks.whose', 'tasks.mine', 'dashboard.counts.own', 'tasks.order']) {
      expect(screen.queryByTestId(gone)).toBeNull();
    }
    // the counters per status stand once, behind "More filters", where the filter is; the order is the shell's
    expect(screen.getAllByTestId('dashboard.counts.status')).toHaveLength(1);
    expect(within(sheet).getByTestId('dashboard.counts.status')).toBeInTheDocument();
    expect(screen.getAllByTestId('tasks.overview.sort')).toHaveLength(1);
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
  });

  it('asks the hub for the tasks of the reader, complete, and counts the same set', async () => {
    const { t, research, old, counted } = await ownWorld();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    await waitFor(() => expect(counted.at(-1)).toBe(''));
    choose('1');
    // the hub lists them: the task Bob created and the one Ada assigned to him - no row says that, no scan finds it
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    for (const wg of [t.wg, research, old]) expect(lists(t, wg).at(-1)).toBe('mine=1&order=activity');
    // the request names no person
    expect(t.client.calls.some((call) => call.target.includes(t.me.id))).toBe(false);
    // nothing is searched in the browser: no bounded scan and no "Search further"
    expect(screen.queryByTestId('tasks.search.status')).toBeNull();
    // the filter is a chip of the bar, counted by "More filters", and "Reset" is offered
    expect(screen.getAllByTestId('calm.filter.chip').map((node) => node.textContent)).toEqual([
      'Whose tasks: My tasks',
    ]);
    expect(screen.getByTestId('calm.filter.more')).toHaveTextContent(/^More filters \(1 active\)$/);
    expect(screen.getByTestId('calm.filter.reset')).toBeInTheDocument();
    // the counters count the same set: the ones behind "More filters", beside the filter
    await waitFor(() => expect(counted.at(-1)).toBe('mine=1'));
    const sheet = screen.getByTestId('calm.filter.sheet');
    const own = within(sheet).getByTestId('dashboard.counts');
    await waitFor(() =>
      expect(within(own).getByTestId('dashboard.count.status.todo')).toHaveAttribute('data-count', '1'),
    );
    expect(within(own).getByTestId('dashboard.count.status.inProgress')).toHaveTextContent('Begun1');
    expect(within(own).getByTestId('dashboard.count.status.completed')).toHaveAttribute('data-count', '0');
    expect(within(own).getByRole('group', { name: 'Tasks by status' })).toBeInTheDocument();
    // every counter stands once on the page, and no second row of figures appeared with the filter
    expect(screen.getAllByTestId('dashboard.counts')).toHaveLength(1);
    expect(screen.getAllByTestId('dashboard.counts.status')).toHaveLength(1);
    expect(screen.queryByTestId('tasks.mine')).toBeNull();
    expect(within(own).getByTestId('dashboard.counts.urgency')).toBeInTheDocument();
    expect(within(own).getByTestId('dashboard.counts.overview')).toBeInTheDocument();
    expect(within(own).getByTestId('dashboard.counts.total')).toHaveAttribute('data-count', '2');
    expect(within(sheet).getByTestId('tickets.filter.assignee')).toBeInTheDocument();
    // one click on a status filters by it at the hub, a second one clears it; the order goes to the hub as well
    fireEvent.click(within(own).getByTestId('dashboard.count.status.todo'));
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('mine=1&order=activity&status=todo'));
    expect(within(own).getByTestId('dashboard.count.status.todo')).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(counted.at(-1)).toBe('status=todo&mine=1'));
    fireEvent.click(within(own).getByTestId('dashboard.count.status.todo'));
    fireEvent.change(screen.getByTestId('tasks.overview.sort'), { target: { value: 'urgency' } });
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('mine=1&order=urgency'));
    // back to everyone's tasks
    choose('');
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(chipKeys()).toEqual([]);
    expect(screen.getByTestId('tasks.overview.sort')).toHaveValue('urgency');
    await waitFor(() => expect(counted.at(-1)).toBe(''));
  });

  it('is the same filter in the list, the table and the board', async () => {
    const { t } = await ownWorld();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    choose('1');
    await waitFor(() => expect(titles()).toHaveLength(2));
    for (const mode of ['board', 'table', 'list'] as const) {
      fireEvent.click(screen.getByTestId(`tasks.mode.${mode}`));
      await waitFor(() => expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', mode));
      expect(document.querySelectorAll('[data-testid="calm.filter.select"][data-key="mine"]')).toHaveLength(1);
      expect(barSelect('mine')).toHaveValue('1');
      expect(chipKeys()).toContain('mine');
      expect(screen.getAllByTestId('dashboard.counts.status')).toHaveLength(1);
      // while the table's title column is the search, the task state stands beside the situation instead of in the
      // sheet; "My tasks" stays in the sheet
      expect(screen.getByTestId('calm.filter.sheet').contains(barSelect('work_state'))).toBe(mode !== 'table');
      expect(screen.getByTestId('calm.filter.sheet').contains(barSelect('mine'))).toBe(true);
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
    choose('1');
    await waitFor(() => expect(router.state.location.search).toBe('?filters=1&mine=1'));
    // the filter replaces the entry: "Back" leaves the page instead of undoing a filter
    expect(router.state.historyAction).toBe('REPLACE');
    choose('');
    await waitFor(() => expect(router.state.location.search).toBe('?filters=1'));
  });

  it('opens with "My tasks" from the address, in German too', async () => {
    const first = await ownWorld();
    mount(first.t, 'de', '?mine=1&filters=1');
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    expect(screen.getByLabelText('Wessen Tasks')).toBe(barSelect('mine'));
    expect(barSelect('mine')).toHaveValue('1');
    expect([...barSelect('mine')!.options].map((option) => option.textContent)).toEqual(['Alle', 'Meine Tasks']);
    expect(screen.getByTestId('calm.filter.chip')).toHaveTextContent('Wessen Tasks: Meine Tasks');
    expect(new Set(lists(first.t, first.t.wg))).toEqual(new Set(['mine=1&order=activity']));
    expect(screen.queryByTestId('dashboard.counts.own')).toBeNull();
  });

  it('takes a value of the address that is not the choice as no filter, and out of the address', async () => {
    const { t } = await ownWorld();
    // a person named in the address is never a filter: the hub resolves the reader itself
    const named = mount(t, 'en', `?mine=${t.ada.id}&filters=1`);
    await waitFor(() => expect(titles()).toHaveLength(3));
    await waitFor(() => expect(named.state.location.search).toBe('?filters=1'));
    expect(barSelect('mine')).toHaveValue('');
    expect(chipKeys()).toEqual([]);
    expect(new Set(lists(t, t.wg))).toEqual(new Set(['order=activity']));
    cleanup();
    // `mine=0` of an address of before the full list had its own ("My tasks" off): everyone's tasks
    const off = mount(t, 'en', '?mine=0&state=idle');
    await waitFor(() => expect(off.state.location.search).toBe('?state=idle'));
    expect(chipKeys()).toEqual(['state']);
    expect(off.state.historyAction).toBe('REPLACE');
  });

  it('says once that the counters could not be loaded, behind "More filters" beside the status', async () => {
    const { t } = await world();
    mount(t, 'en', '?mine=1&filters=1');
    await waitFor(() => expect(titles()).toHaveLength(2));
    const own = within(screen.getByTestId('calm.filter.sheet')).getByTestId('dashboard.counts');
    expect(await within(own).findByTestId('dashboard.counts.error')).toHaveTextContent(
      'The counts could not be loaded.',
    );
    expect(screen.getAllByTestId('dashboard.counts.error')).toHaveLength(1);
    expect(within(own).getByTestId('dashboard.count.status.todo')).toHaveTextContent('To do–');
  });
});
