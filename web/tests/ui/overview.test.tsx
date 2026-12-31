// U-WEB-ui-tasks (overview, KOR-32): the task overview of an organization in jsdom against the core test world – the
// readable workgroups only (an unreadable one is never requested nor offered), the merged rows with their workgroup,
// the filters (state, workgroup, title search), "All tasks | My tasks" (the hub's filter `mine=1`, its status counters
// and order in view, the address `?mine=1`), the empty states, errors with retry, "Load more", and the
// fallback when the chosen workgroup is no longer readable. The Playwright spec runs the same screen against the hub.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { SITUATIONS } from '../../src/core/attention/situation';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { OVERVIEWS } from '../../src/core/tasks/filters';
import { I18nProvider } from '../../src/ui/i18n';
import { PICKER_LIMIT } from '../../src/ui/lists/Picker';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { record as attention } from '../core/attention/rows';
import { idOf } from '../core/log/world';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { explained } from './explained';
import { choices, chooseValue } from './lists/choose';
import { readOn } from './reach';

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

/** A select of the filters: the situation (behind "More filters and counts") or the task state (the filter card). */
const barSelect = (key: 'situation' | 'work_state') =>
  document.querySelector<HTMLSelectElement>(
    `[data-testid="tasks.filter.${key === 'work_state' ? 'work-state' : key}"]`,
  );
/** "Only my tasks" of the filter card. */
const mineBox = () => document.querySelector<HTMLInputElement>('[data-testid="tasks.filter.mine"]');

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
    by_situation: {
      answer: 1,
      person: 0,
      merge: 0,
      decision: 0,
      stuck: 0,
      paused: 0,
      pull: 0,
      result: 0,
      todo: 1,
      working: 1,
    },
    // the hub's tasks per task state of the whole list, more than the rows the board loads (DFX-WORK-STATES)
    by_work_state: { merge: 0, waiting: 4, working: 6, noagent: 12, done: 9 },
    done_today: 2,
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
    // choosing a card opens the preview as a dialog (the prototype's board at every width): its facts, "Cancel" and
    // "Open task", the way to the task's tab "Details"
    const chosenCard = screen.getAllByTestId('tasks.board.card')[0]!;
    expect(chosenCard.tagName).toBe('BUTTON');
    expect(chosenCard).toHaveAttribute('aria-haspopup', 'dialog');
    fireEvent.click(chosenCard);
    const dialog = screen.getByTestId('tasks.preview-dialog');
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(within(dialog).getByTestId('tasks.preview')).toHaveAttribute('data-task', chosenCard.dataset.task!);
    expect(within(dialog).getByTestId('tasks.preview.open').getAttribute('href')).toContain('?tab=details');
    fireEvent.click(within(dialog).getByTestId('tasks.preview-dialog.cancel'));
    expect(screen.queryByTestId('tasks.preview-dialog')).toBeNull();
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
    ])
      expect(first.querySelector(`[data-column="${column}"]`)).toHaveAttribute('data-label', label);
    // the prototype's row: title, workgroup, state and time - the other facts stand in the preview
    expect(first.querySelector('[data-column="owner"]')).toBeNull();
    // the last activity is a control of its own: its cell carries the label of its column, its button the time
    expect(within(first).getByTestId('tasks.row.activity').closest('td')).toHaveAttribute(
      'data-label',
      'Last activity',
    );
    expect(within(first).getByRole('button', { name: /show the exact time$/ })).toBeInTheDocument();
    for (const heading of ['Title', 'Workgroup', 'Status', 'Last activity']) {
      expect(screen.getAllByText(heading).length).toBeGreaterThan(0);
    }
    // the table, kept as the third view, shows the task state as ring and word in its column after the title
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    const tableRow = (task: string) =>
      screen.getAllByTestId('table.row').find((row) => row.dataset.task === task) ?? null;
    await waitFor(() => expect(tableRow('work')).not.toBeNull());
    const stateCell = tableRow('work')!.querySelector<HTMLElement>('[data-column="work_state"]')!;
    expect(within(stateCell).getByTestId('table.value')).toHaveTextContent(/^Running$/);
    expect(stateCell.querySelector('svg')).not.toBeNull();
    const heads = screen.getAllByTestId('table.header').map((item) => item.dataset.column);
    expect(heads.indexOf('work_state')).toBe(heads.indexOf('title') + 1);
    // the column orders by the design's order of the states, a task the hub names no state for last
    const stateHead = screen.getAllByTestId('table.header').find((head) => head.dataset.column === 'work_state')!;
    fireEvent.click(within(stateHead).getByTestId('table.sort'));
    const tableOrder = () => screen.getAllByTestId('table.row').map((row) => row.dataset.task);
    await waitFor(() => expect(tableOrder()).toEqual(['wait', 'work', 'idle', 'closed', 'missing']));
    fireEvent.click(within(stateHead).getByTestId('table.sort'));
    await waitFor(() => expect(tableOrder()).toEqual(['closed', 'idle', 'work', 'wait', 'missing']));
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    await waitFor(() => expect(screen.getByTestId('tasks.list')).toBeInTheDocument());
    const status = screen.getByTestId('tickets.filter.overview');
    expect(screen.getAllByTestId('tickets.filter.overview')).toHaveLength(1);
    // "Any" and the twelve states: thirteen options, so the field is the searched one, which shows ten of them at a time
    fireEvent.click(status);
    expect(choices(status)).toHaveLength(PICKER_LIMIT);
    expect(screen.getByTestId('tickets.filter.overview.more')).toHaveTextContent('Showing 10 of 13');
    await waitFor(() => expect(choices(status)[1]).toHaveTextContent(/^Waiting for an answer \(1\)$/));
    // every one of the thirteen is found by its own name, as the first match
    const found = new Set(choices(status).map((option) => option.dataset.value));
    for (const name of ['Not known', 'Goes on by itself', 'Running']) {
      fireEvent.change(status, { target: { value: name } });
      expect(choices(status)[0]).toHaveTextContent(name);
      found.add(choices(status)[0]!.dataset.value);
    }
    expect(choices(status)[0]).toHaveTextContent(/^Running \(1\)$/);
    expect(found).toEqual(new Set(['', ...OVERVIEWS]));
  });

  it('keeps a list situation choice while the board requests and shows every overview column', async () => {
    const t = await boardWorld();
    mount(t);
    await screen.findByTestId('tasks.list');
    chooseValue(screen.getByTestId('tickets.filter.overview'), 'answer', 'an answer');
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
    expect(screen.getByTestId('tickets.filter.overview')).toHaveAttribute('data-value', 'answer');
    expect(screen.getByTestId('dashboard.count.overview.answer')).not.toBeDisabled();
    expect(screen.getByTestId('dashboard.count.overview.answer')).toHaveAttribute('aria-pressed', 'true');
  });

  it("shows one chosen board column below md, each column with the hub's count of its state", async () => {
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
    // the hub's `by_work_state` of the same list key, not the one loaded row of the column (rule E-58)
    await waitFor(() => expect(screen.getByTestId('tasks.board.count.noagent')).toHaveTextContent(/^12$/));
    expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(1);
    expect(screen.queryByTestId('tasks.board.column.waiting')).toBeNull();
    // a filter of the browser narrows the rows but not the hub's figure: the columns then name no number
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'No agent' } });
    await waitFor(() => expect(screen.queryByTestId('tasks.board.count.noagent')).toBeNull());
  });

  it('names no number in the board columns while a task state is chosen', async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    const t = await boardWorld();
    mount(t, 'en', '?filters=1&work_state=noagent');
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    await screen.findByTestId('tasks.board.column.noagent');
    // the counters are read for the key with the state, but `by_work_state` counts every state, while the board holds
    // the cards of the chosen one: no column names a figure then (rule E-58)
    await waitFor(() =>
      expect(
        t.client.calls.some(
          (call) =>
            call.target.startsWith(`/v1/orgs/${t.org}/tasks/counts`) && call.target.includes('work_state=noagent'),
        ),
      ).toBe(true),
    );
    await waitFor(() => expect(screen.getByTestId('tasks.board.column.waiting')).toBeInTheDocument());
    expect(screen.queryAllByTestId(/^tasks\.board\.count\./)).toHaveLength(0);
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
    await screen.findByTestId('tasks.board.window.older');
    expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(1);
    expect(screen.getByTestId('tasks.board.empty.working')).toHaveTextContent('No tasks in this column');
    readOn('tasks.board.window');
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(2));
    expect(screen.queryByTestId('tasks.board.window.older')).toBeNull();
  });

  it('keeps one overview list row within its element budget', async () => {
    const t = await boardWorld();
    mount(t);
    const rows = await screen.findAllByTestId('tasks.row');
    // the card table's row: five cells, the title's link and facts, the ring of the state, the time's control
    expect(rows[0]!.getElementsByTagName('*').length).toBeLessThanOrEqual(32);
  });

  it('shows the chosen task in the preview beside the table from 1100 px, with every fact of its row', async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: query === '(min-width: 1100px)' || query === '(min-width: 861px)',
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    );
    const t = await boardWorld();
    mount(t);
    await screen.findAllByTestId('tasks.row');
    // the first row until one is chosen: its title, its state as ring and word, its facts and "Open task"
    const preview = await screen.findByTestId('tasks.preview');
    const first = screen.getAllByTestId('tasks.row')[0]!;
    expect(preview).toHaveAttribute('data-task', first.dataset.task);
    expect(first).toHaveAttribute('data-selected', 'true');
    expect(screen.getByTestId('tasks.list-layout')).toHaveClass(
      'grid',
      'grid-cols-[minmax(0,1fr)_minmax(320px,400px)]',
    );
    // the prototype's facts in its order, as plain words: workgroup, person, last activity, agent, ticket status,
    // urgency, topic, created, repository, pull request - no badge, no chip
    expect(
      within(within(preview).getByTestId('tasks.preview.facts'))
        .getAllByRole('term')
        .map((term) => term.textContent),
    ).toEqual([
      'Workgroup',
      'Person',
      'Last activity',
      'Agent',
      'Ticket status',
      'Urgency',
      'Topic',
      'Created',
      'Repository',
      'Pull request',
    ]);
    for (const id of [
      'tasks.row.person',
      'tasks.row.agent',
      'tasks.row.status',
      'tasks.row.urgency',
      'tasks.row.topic',
    ])
      expect(within(preview).getByTestId(id)).toBeInTheDocument();
    for (const gone of ['tasks.row.ticket', 'tasks.row.modes', 'tasks.row.monitor', 'tasks.row.analysis'])
      expect(within(preview).queryByTestId(gone)).toBeNull();
    expect(within(preview).getByTestId('tasks.preview.repo')).toHaveTextContent(/^None$/);
    expect(within(preview).getByTestId('tasks.preview.pulls')).toHaveTextContent(/^None$/);
    expect(within(preview).getByTestId('tasks.preview.open').getAttribute('href')).toContain('?tab=details');
    expect(preview).toHaveClass('lg:sticky', 'lg:overflow-y-auto');
    // a click on another row shows that task; the title is a button there, the row's link is "Open task"
    const other = screen.getAllByTestId('tasks.row')[1]!;
    const choose = within(other).getByTestId('tasks.row.select');
    expect(choose.tagName).toBe('BUTTON');
    fireEvent.click(choose);
    expect(screen.getByTestId('tasks.preview')).toHaveAttribute('data-task', other.dataset.task);
    expect(choose).toHaveAttribute('aria-pressed', 'true');
    expect(within(first).queryByTestId('tasks.row.open')).toBeNull();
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
    // the arrow says what the rows show: "Last activity" starts with the newest first, as descending
    const activitySort = screen
      .getAllByTestId('tasks.card-table.sort')
      .find((button) => button.dataset.column === 'activity')!;
    const times = () =>
      screen.getAllByTestId('tasks.row').map((row) => Date.parse(row.querySelector('time')!.getAttribute('datetime')!));
    fireEvent.click(activitySort);
    expect(activitySort.closest('th')).toHaveAttribute('aria-sort', 'descending');
    expect(times()).toEqual([...times()].sort((a, b) => b - a));
    fireEvent.click(activitySort);
    expect(activitySort.closest('th')).toHaveAttribute('aria-sort', 'ascending');
    expect(times()).toEqual([...times()].sort((a, b) => a - b));
    // the title on one line, cut with an ellipsis, the whole title on hover; its cell takes the room the others leave
    const title = screen.getAllByTestId('tasks.row.title').find((node) => node.textContent === 'Working task')!;
    expect(title).toHaveClass('block', 'truncate');
    // in the weight of the row's control (the prototype's `.row-hit`, semibold), not a weight of its own
    expect(title).not.toHaveClass('font-medium');
    expect(title.parentElement).toHaveClass('font-semibold');
    expect(title).toHaveAttribute('title', 'Working task');
    expect(title.closest('td')).toHaveClass('md:w-full', 'md:max-w-0');
    // the workgroup as the prototype's card tables show it: from 1181 px only (left out on a phone and up to 1180 px)
    const wgCell = title.closest('tr')!.querySelector('[data-testid="tasks.row.wg"]')!.closest('td')!;
    expect(wgCell).toHaveClass('hidden', 'min-[1181px]:table-cell');
    expect(wgCell).not.toHaveClass('md:table-cell');
    const wgHead = screen.getByTestId('tasks.card-table').querySelector('th[data-column="workgroup"]')!;
    expect(wgHead).toHaveClass('max-[1180px]:hidden');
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
    // on a phone, and up to 1180 px as the prototype's card tables, the workgroup is left out, never the state or the
    // time
    expect(rows[0]!.querySelector('[data-column="workgroup"]')).toHaveClass('hidden', 'min-[1181px]:table-cell');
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
    // the head of the design: "Tasks" with "Capture task" and the view switch on its right
    const head = screen.getByTestId('tasks.overview.head');
    expect(within(head).getByRole('heading', { level: 1 })).toHaveTextContent(/^Tasks$/);
    expect(within(head).getByTestId('tasks.overview.head.tools')).toContainElement(capture);
    expect(within(head).getByTestId('tasks.overview.head.tools')).toContainElement(screen.getByTestId('tasks.mode'));
    // the filter card (the prototype's `filterCard`): the search, the workgroup, the task state and "Only my tasks";
    // "Reset" only while a filter is set; no filter is a chip
    const card = screen.getByTestId('tasks.filter-card');
    for (const id of ['tasks.filter.search', 'tasks.filter.wg', 'tasks.filter.work-state', 'tasks.filter.mine'])
      expect(card).toContainElement(screen.getByTestId(id));
    expect([...barSelect('work_state')!.options].map((option) => option.textContent)).toEqual([
      'All',
      'Waiting for merge',
      'Waiting',
      'Running',
      'Goes on by itself',
      'Not known',
      'No agent',
      'Finished',
    ]);
    expect([...screen.getByTestId<HTMLSelectElement>('tasks.filter.wg').options][0]).toHaveTextContent(/^All$/);
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    expect(screen.queryByTestId('calm.filter')).toBeNull();
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    // every other filter, the order and the counters stand in "More filters and counts", closed until opened; the
    // opened card is named in the address
    const more = screen.getByTestId('tasks.filters.more.toggle');
    expect(more).toHaveTextContent(/^More filters and counts$/);
    expect(more).toHaveAttribute('aria-expanded', 'false');
    expect(barSelect('situation')).toBeNull();
    // no row of grouping, saved views and "Manage labels" above the list (at 390 px it stacked there)
    expect(screen.queryByTestId('tasks.views')).toBeNull();
    expect(screen.queryByTestId('tasks.labels.manage')).toBeNull();
    fireEvent.click(more);
    expect(router.state.location.search).toBe('?filters=1');
    const panel = screen.getByTestId('tasks.more-filters');
    for (const id of [
      'tasks.filter.situation',
      'tasks.filter',
      'tasks.overview.sort',
      'tickets.filter.overview',
      'tickets.filter.status',
      'tickets.filter.urgency',
      'tickets.filter.assignee',
      'tickets.filter.topic',
      'tickets.filter.github-org',
      'tickets.filter.github-repo',
      'dashboard.counts',
      // the grouping, the saved views and "Manage labels" (ADR-455) stand here too, with every function
      'tasks.views',
      'tasks.labels.manage',
    ])
      expect(panel).toContainElement(screen.getByTestId(id));
    // "All" and every situation of the closed list; a native select, so there are at most ten (`PickerSelect`)
    expect(barSelect('situation')!.tagName).toBe('SELECT');
    expect([...barSelect('situation')!.options].map((option) => option.value)).toEqual(['', ...SITUATIONS]);
    expect(barSelect('situation')!.options.length).toBeLessThanOrEqual(PICKER_LIMIT);
    for (const id of ['tasks.filter.search', 'tasks.filter.wg', 'tasks.filter.work-state', 'tasks.filter.mine'])
      expect(screen.getAllByTestId(id)).toHaveLength(1);
    // a second click closes it and takes it out of the address
    fireEvent.click(more);
    expect(barSelect('situation')).toBeNull();
    expect(router.state.location.search).toBe('');
  });

  it('merges the readable workgroups newest activity first and never requests the others', async () => {
    const { t, research, secret, old } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report', 'Invoice check']));
    expect(screen.getByTestId('tasks.overview.head.title')).toHaveTextContent(/^Tasks$/);
    expect(screen.getByTestId('tasks.overview')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.queryByTestId('tasks.overview.back')).toBeNull();
    expect(screen.getAllByTestId('tasks.row.wg').map((node) => node.textContent)).toEqual([
      'Default',
      'Research',
      'Default',
    ]);
    // the list is the design's card table: one card (radius 12, a 1 px line, the surface) at every width
    expect(screen.getByTestId('tasks.card-table.card')).toHaveClass(
      'rounded-lg',
      'border',
      'border-gray-200',
      'bg-white',
    );
    expect(screen.getByTestId('tasks.card-table')).toHaveAttribute('data-layout', 'card');
    // at most 480 px high from `md`, the rows scrolling under the head (the prototype's capped table)
    expect(screen.getByTestId('tasks.card-table').closest('[data-capped]')).toHaveClass('md:max-h-[480px]');
    const firstRow = screen.getAllByTestId('tasks.row')[0]!;
    // a phone shows the row in two lines (the title, then the state and the time), from `md` a table row; the title's
    // control covers the whole row (`ROW_HIT`), and the last activity is a control of its own above it; below 1100 px
    // (no preview beside the table) choosing the row opens the preview as a dialog, as the prototype
    expect(firstRow).toHaveClass('flex', 'flex-wrap', 'md:table-row');
    const rowButton = within(firstRow).getByTestId('tasks.row.select');
    expect(rowButton).toHaveClass('after:absolute', 'after:inset-0');
    expect(rowButton).toHaveAttribute('aria-haspopup', 'dialog');
    expect(rowButton).not.toHaveAttribute('aria-pressed');
    fireEvent.click(rowButton);
    const dialog = screen.getByTestId('tasks.preview-dialog');
    expect(within(dialog).getByTestId('tasks.preview')).toHaveAttribute('data-task', firstRow.dataset.task!);
    expect(within(dialog).getByTestId('tasks.preview.open').getAttribute('href')).toContain('?tab=details');
    fireEvent.click(within(dialog).getByTestId('tasks.preview-dialog.cancel'));
    expect(screen.queryByTestId('tasks.preview-dialog')).toBeNull();
    expect(within(firstRow).getByTestId('tasks.row.activity').closest('a')).toBeNull();
    expect(within(firstRow).getByTestId('tasks.row.activity').parentElement).toHaveClass('relative', 'z-[1]');
    expect(within(firstRow).getByTestId('tasks.row.activity.toggle').tagName).toBe('BUTTON');
    const requested = listed(t);
    for (const wg of [t.wg, research, old]) expect(requested).toContain(`/v1/workgroups/${wg}/tasks`);
    expect([...requested].some((target) => target.includes(secret))).toBe(false);
    const options = within(screen.getByTestId('tasks.filter.wg')).getAllByRole('option');
    expect(options.map((node) => node.textContent)).toEqual(['All', 'Default', 'Research', 'Workgroup (archived)']);
  });

  it('filters by workgroup, "My tasks", title and state, and clears the filters', async () => {
    const { t, research } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'REPORT' } });
    expect(titles()).toEqual(['Weekly report', 'Market report']);
    // "Only my tasks" is the hub's filter (`mine=1`): the tasks the reader created or is assigned to, two of the three
    fireEvent.click(mineBox()!);
    expect(mineBox()).toBeChecked();
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report']));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'invoice' } });
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    // no chips: the fields of the card show what is set, and the one "Reset" clears every filter of the list
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('');
    expect(mineBox()).not.toBeChecked();
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    // a field set alone: "Reset" is offered; "All" again clears it
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: '' } });
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    await waitFor(() => expect(titles()).toHaveLength(3));
    // the state of the task (the five words of the design) is the hub's filter `work_state`
    fireEvent.change(barSelect('work_state')!, { target: { value: 'waiting' } });
    await waitFor(() =>
      expect(t.client.calls.some((call) => call.target.includes(`${t.wg}/tasks?work_state=waiting`))).toBe(true),
    );
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    fireEvent.change(barSelect('work_state')!, { target: { value: '' } });
    // the state of the run behind "More filters and counts"
    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'working' } });
    await waitFor(() =>
      expect(t.client.calls.some((call) => call.target.includes(`${t.wg}/tasks?state=working`))).toBe(true),
    );
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: '' } });
    expect(screen.getByTestId('tasks.filter')).toHaveValue('');
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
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
    expect(explained('tasks.overview.info')).toContain('Öffne „Start“');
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
    readOn('tasks.list');
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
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
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'invoice' } });
    // no "Load more" click: the match on the next page appears, and the end of the lists ends the loading
    await waitFor(() => expect(titles()).toEqual(['Hidden invoice']));
    expect(pages).toHaveLength(2);
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'nothing' } });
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
    const router = mount(t, 'en', '?situation=mine&filters=1');
    const shown = () => new URLSearchParams(router.state.location.search).get('situation');
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(screen.getByTestId('attention.group.needs_decision')).toHaveTextContent('Waiting for me');
    expect(within(screen.getByTestId('attention.item')).getByTestId('tasks.row.title')).toHaveTextContent(
      'Weekly report',
    );
    // "Waiting for me" asks for the decisions of the user's own tasks; the list of all tasks gives way to it
    expect(asked[0]!.get('mine')).toBe('1');
    expect(asked[0]!.get('since')).toBeNull();
    expect(barSelect('situation')).toHaveValue('mine');
    // the one page keeps its head and its filter card: the search narrows the situation's list by title
    expect(screen.getByTestId('tasks.filter.search')).toBeInTheDocument();
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.table')).toBeNull();
    expect(screen.queryByTestId('tasks.dashboard')).toBeNull();
    // "Finished today": the tasks closed since local midnight (HOT-53), with its own empty text
    fireEvent.change(barSelect('situation')!, { target: { value: 'done' } });
    expect(await screen.findByTestId('attention.empty')).toHaveTextContent('Nothing finished today.');
    expect(shown()).toBe('done');
    const done = asked.at(-1)!;
    expect([done.get('situation'), done.get('mine')]).toEqual(['closed', null]);
    expect(new Date(done.get('since')!).getHours()).toBe(0);
    fireEvent.change(barSelect('situation')!, { target: { value: 'blocked' } });
    expect(await screen.findByTestId('attention.group.blocked')).toHaveTextContent('Stuck');
    expect(asked.at(-1)!.get('category')).toBe('blocked');
    // "All" returns to the full list
    fireEvent.change(barSelect('situation')!, { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(shown()).toBeNull();
    fireEvent.change(barSelect('situation')!, { target: { value: 'working' } });
    expect(await screen.findByTestId('attention.group.working')).toHaveTextContent('Running');
    expect(shown()).toBe('working');
    // the card's search narrows the situation's list by title; "Reset" clears it and returns to all tasks
    fireEvent.change(barSelect('situation')!, { target: { value: 'mine' } });
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'nothing like it' } });
    expect(await screen.findByTestId('attention.none')).toBeInTheDocument();
    expect(screen.queryByTestId('attention.item')).toBeNull();
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'WEEKLY' } });
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(shown()).toBeNull();
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('');
    expect(barSelect('situation')).toHaveValue('');
  });

  it('opens with what an address asks for: a counter as its filter, "Capture task" as the form', async () => {
    const { t } = await world();
    // a clicked status counter: the ticket status is set, shown by its field and "Reset", and sent to the hub
    const counter = mount(t, 'en', '?status=todo');
    await waitFor(() => expect(t.client.calls.some((call) => call.target.includes('status=todo'))).toBe(true));
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    expect(screen.getByTestId('tickets.capture.open')).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(screen.getByTestId('tasks.filters.more.toggle'));
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
    // the parameter is the state of the filter, both ways: another choice replaces it, "All" removes it
    fireEvent.change(screen.getByTestId('tickets.filter.status'), { target: { value: 'inProgress' } });
    expect(counter.state.location.search).toBe('?status=inProgress&filters=1');
    fireEvent.change(screen.getByTestId('tickets.filter.status'), { target: { value: '' } });
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('');
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    expect(counter.state.location.search).toBe('?filters=1');
    cleanup();
    // the urgent counter, and "Capture task" of Home
    const captured = mount(t, 'en', '?urgency=urgent&capture=1');
    await waitFor(() => expect(t.client.calls.some((call) => call.target.includes('urgency=urgent'))).toBe(true));
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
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
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(captured.state.location.search).toBe('');
    cleanup();
    // values the address cannot name are ignored
    mount(t, 'en', '?status=later&urgency=soon&capture=yes');
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    expect(screen.getByTestId('tickets.capture.open')).toHaveAttribute('aria-expanded', 'false');
    expect(t.client.calls.some((call) => call.target.includes('status=later'))).toBe(false);
  });

  it('keeps every filter and the order in the address, so a reload restores the list', async () => {
    const { t, research } = await world();
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const set = (id: string, value: string) => fireEvent.change(screen.getByTestId(id), { target: { value } });
    set('tasks.filter.search', 'report');
    fireEvent.click(mineBox()!);
    set('tasks.filter.wg', research);
    set('tasks.filter.work-state', 'noagent');
    set('tasks.filter', 'idle');
    chooseValue(screen.getByTestId('tickets.filter.overview'), 'todo', 'no agent');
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
      work_state: 'noagent',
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
    await waitFor(() => expect(screen.getByTestId('tasks.filter.search')).toHaveValue('report'));
    expect(mineBox()).toBeChecked();
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue(research);
    expect(barSelect('work_state')).toHaveValue('noagent');
    expect(screen.getByTestId('tasks.filter')).toHaveValue('idle');
    expect(screen.getByTestId('tickets.filter.overview')).toHaveAttribute('data-value', 'todo');
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('high');
    expect(screen.getByTestId('tickets.filter.assignee')).toHaveValue('none');
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue('none');
    expect(screen.getByTestId('tasks.overview.sort')).toHaveValue('urgency');
    expect(screen.getByTestId('tickets.filter.github-org')).toHaveValue('');
    // no chips: the fields show the filters, and "Reset" is offered
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    await waitFor(() =>
      expect(
        t.client.calls.some(
          (call) =>
            call.target.includes(
              `${research}/tasks?state=idle&status=todo&urgency=high&assignee=none&topic=none&situation=todo`,
            ) && call.target.includes('work_state=noagent'),
        ),
      ).toBe(true),
    );
  });

  it('ignores an unknown situation in the address, in German too', async () => {
    const { t } = await world();
    mount(t, 'de', '?situation=later&filters=1');
    await waitFor(() => expect(titles()).toHaveLength(3));
    const select = barSelect('situation')!;
    expect(select).toHaveValue('');
    expect(
      within(select)
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['Alle', 'Wartet auf mich', 'Steckt fest', 'Läuft', 'Heute fertig']);
    expect(screen.getByTestId('tasks.overview.head.title')).toHaveTextContent(/^Tasks$/);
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
          pull: 0,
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

  /** "Only my tasks" on (`'1'`) or off (`''`). */
  const choose = (value: '' | '1') => {
    if (mineBox()!.checked !== (value === '1')) fireEvent.click(mineBox()!);
  };

  it('lists the tasks finished today of the address `done_today=1`, named, until it is removed', async () => {
    const { t } = await ownWorld();
    mount(t, 'en', '?done_today=1');
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('done_today=UTC&order=activity'));
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('order=activity'));
  });

  it('removes "Finished today" alone by its own button and keeps the other filters', async () => {
    const { t } = await ownWorld();
    mount(t, 'en', '?done_today=1&mine=1');
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('done_today=UTC&mine=1&order=activity'));
    const active = screen.getByTestId('tasks.filter.active');
    expect(active).toHaveTextContent('Status: Finished today');
    expect(active).toHaveAccessibleName('Remove the filter Status: Finished today');
    fireEvent.click(active);
    await waitFor(() => expect(lists(t, t.wg).at(-1)).toBe('mine=1&order=activity'));
    expect(screen.queryByTestId('tasks.filter.active')).toBeNull();
    expect(mineBox()).toBeChecked();
  });

  it('is "Only my tasks" of the filter card, a native checkbox, and opens calm', async () => {
    const { t } = await ownWorld();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const card = screen.getByTestId('tasks.filter-card');
    const mine = mineBox()!;
    expect(card).toContainElement(mine);
    expect(screen.getByLabelText('Only my tasks')).toBe(mine);
    expect(mine).toHaveAttribute('type', 'checkbox');
    expect(mine).not.toBeChecked();
    // its line is at least 44 px high below `md` (the design's 40 px from `md`)
    expect(mine.closest('label')).toHaveClass('h-11', 'md:h-10');
    // there is one "My tasks" on the page: no switch and no row of figures of its own
    for (const gone of ['tasks.whose', 'tasks.mine', 'dashboard.counts.own', 'tasks.order']) {
      expect(screen.queryByTestId(gone)).toBeNull();
    }
    // the counters per status stand once, behind "More filters and counts", as the order
    const more = screen.getByTestId('tasks.more-filters');
    expect(screen.getAllByTestId('dashboard.counts.status')).toHaveLength(1);
    expect(within(more).getByTestId('dashboard.counts.status')).toBeInTheDocument();
    expect(within(more).getAllByTestId('tasks.overview.sort')).toHaveLength(1);
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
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
    // the box is checked, no chip names it, and "Reset" is offered
    expect(mineBox()).toBeChecked();
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    // the counters count the same set: the ones behind "More filters and counts"
    await waitFor(() => expect(counted.at(-1)).toBe('mine=1'));
    const sheet = screen.getByTestId('tasks.more-filters');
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
    expect(mineBox()).not.toBeChecked();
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
      expect(screen.getAllByTestId('tasks.filter.mine')).toHaveLength(1);
      expect(mineBox()).toBeChecked();
      expect(screen.getAllByTestId('dashboard.counts.status')).toHaveLength(1);
      // the filter card holds it in every mode; while the table's title column is the search, the card shows none
      expect(screen.getByTestId('tasks.filter-card')).toContainElement(mineBox());
      expect(screen.queryByTestId('tasks.filter.search') === null).toBe(mode === 'table');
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
    expect(screen.getByLabelText('Nur meine Tasks')).toBe(mineBox());
    expect(mineBox()).toBeChecked();
    expect(screen.getByTestId('tasks.filter.reset')).toHaveTextContent('Zurücksetzen');
    expect(new Set(lists(first.t, first.t.wg))).toEqual(new Set(['mine=1&order=activity']));
    expect(screen.queryByTestId('dashboard.counts.own')).toBeNull();
  });

  it('takes a value of the address that is not the choice as no filter, and out of the address', async () => {
    const { t } = await ownWorld();
    // a person named in the address is never a filter: the hub resolves the reader itself
    const named = mount(t, 'en', `?mine=${t.ada.id}&filters=1`);
    await waitFor(() => expect(titles()).toHaveLength(3));
    await waitFor(() => expect(named.state.location.search).toBe('?filters=1'));
    expect(mineBox()).not.toBeChecked();
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    expect(new Set(lists(t, t.wg))).toEqual(new Set(['order=activity']));
    cleanup();
    // `mine=0` of an address of before the full list had its own ("My tasks" off): everyone's tasks
    const off = mount(t, 'en', '?mine=0&state=idle');
    await waitFor(() => expect(off.state.location.search).toBe('?state=idle'));
    expect(mineBox()).not.toBeChecked();
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    expect(off.state.historyAction).toBe('REPLACE');
  });

  it('says once that the counters could not be loaded, behind "More filters" beside the status', async () => {
    const { t } = await world();
    mount(t, 'en', '?mine=1&filters=1');
    await waitFor(() => expect(titles()).toHaveLength(2));
    const own = within(screen.getByTestId('tasks.more-filters')).getByTestId('dashboard.counts');
    expect(await within(own).findByTestId('dashboard.counts.error')).toHaveTextContent(
      'The counts could not be loaded.',
    );
    expect(screen.getAllByTestId('dashboard.counts.error')).toHaveLength(1);
    expect(within(own).getByTestId('dashboard.count.status.todo')).toHaveTextContent('To do–');
  });
});

const deployItem = (wg: string) => ({
  target: '0190f000-0000-7000-8000-0000000000d1',
  request: 'ab'.repeat(32),
  wg,
  category: 'needs_decision',
  reason: 'approval',
  ref: `deploy:0190f000-0000-7000-8000-0000000000d1:${'ab'.repeat(32)}`,
  link: `/deploy/0190f000-0000-7000-8000-0000000000d1/${'ab'.repeat(32)}`,
  since: '2026-12-21T09:00:00.000Z',
  not_after: '2099-12-22T09:00:00.000Z',
});

describe('the open deploy requests beside "Waiting for me" (ADR-849 section 7)', () => {
  it("leads to their page with the hub's number above the tasks", async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/attention`, () => ({ items: [], next_before: null }));
    t.client.on(`GET /v1/orgs/${t.org}/deploy-attention`, () => ({
      items: [deployItem(t.wg)],
      next_before: null,
      total: 1,
    }));
    mount(t, 'en', '?situation=mine&filters=1');
    const way = await screen.findByTestId('tasks.situation.deploys');
    expect(way).toHaveTextContent(/^Production deploys waiting for your approval \(1\)$/);
    expect(way).toHaveAttribute('href', `/o/${t.org}/deploys`);
    expect(await screen.findByTestId('attention.empty')).toHaveTextContent('No task of yours waits for your decision.');
    expect(screen.queryByTestId('home.deploys.open')).toBeNull();
  });
});
