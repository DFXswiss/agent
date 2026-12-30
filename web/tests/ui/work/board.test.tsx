// U-WEB-work-board (ADR-906 sections 3 and 10; WM-20): the status board of a topic - the board the hub computes, its
// columns with the hub's counts, WIP limits and marks (never the hub's count of every task), its first ten cards and the
// way to a column's full list, its summary, its swimlanes closed by default, its quick filters as one query whose hub
// part goes with every read, and moving a card with the shared drag and drop: to another column (its status and its
// place at the column's top, one write) or up and down in its column (its rank) - the pending mark until the hub
// answered, then the board read again, or the old place with the refusal in words. With the switch off the board is no
// view of a topic, and the overview's board keeps its label.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { BOARD_KIND } from '../../../src/core/work/board';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { I18nProvider } from '../../../src/ui/i18n';
import { BoardColumnScreen } from '../../../src/ui/screens/board/BoardColumnScreen';
import { BoardLanesScreen } from '../../../src/ui/screens/board/BoardLanesScreen';
import { BoardScreen } from '../../../src/ui/screens/board/BoardScreen';
import { onlyOf } from '../../../src/ui/screens/board/parts';
import { ViewSwitch } from '../../../src/ui/screens/tasks/OverviewScreen';
import type { TopicViewContext } from '../../../src/ui/screens/topics/context';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { servedViews, topicViews } from '../../../src/ui/work/topicViews';
import '../../../src/core/i18n/lazy/ticketing';
import { putSealed, sealed, STATUS, TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { readOn } from '../reach';
import { held, named, titled } from '../task-page/kit';
import { task } from './timeline-kit';
import { mountWork, workWorld, type WorkWorld } from './world';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const BOARD = '0190f000-0000-7000-8000-00000000b001';
const TODO = '0190f000-0000-7000-8000-00000000b101';
const DOING = '0190f000-0000-7000-8000-00000000b102';
const DONE = '0190f000-0000-7000-8000-00000000b103';
const A = '0190f000-0000-7000-8000-0000000000a1';
const B = '0190f000-0000-7000-8000-0000000000a2';
const C = '0190f000-0000-7000-8000-0000000000a3';
const F1 = '0190f000-0000-7000-8000-00000000f0f1';
const F2 = '0190f000-0000-7000-8000-00000000f0f2';

interface Column {
  readonly id: string;
  readonly statuses: string[];
  readonly wip: number | null;
  ids: string[];
  /** The hub's figures when a test names them (else those of `ids`). */
  count?: number;
  wipCount?: number;
  over?: boolean;
}

interface BoardWorld {
  readonly t: WorkWorld;
  readonly rows: Record<string, TaskRow>;
  readonly columns: Column[];
  swimlane: 'none' | 'assignee' | 'epic' | 'urgency';
  /** The lane of each card on a board with a swimlane. */
  readonly lanes: Record<string, string>;
}

function boardBody(w: BoardWorld): Record<string, unknown> {
  return {
    board_id: BOARD,
    topic_id: TOPIC,
    computed: false,
    mode: 'kanban',
    swimlane: w.swimlane,
    position: 1,
    version: 2,
    archived_at: null,
    estimate_unit: 'tasks',
    columns: w.columns.map((column) => ({
      column_id: column.id,
      statuses: column.statuses,
      wip_max: column.wip,
      archived_at: null,
    })),
    unmapped: [],
  };
}

/** The hub's view of the board for a read (`target`): one lane with `lane=`. */
function viewAnswer(w: BoardWorld, target: string): Record<string, unknown> {
  const params = new URLSearchParams(target.split('?')[1] ?? '');
  const lane = params.get('lane');
  const of = (ids: string[]) => (lane === null ? ids : ids.filter((id) => w.lanes[id] === lane));
  const columns = w.columns.map((column) => {
    const ids = of(column.ids);
    return {
      column_id: column.id,
      statuses: column.statuses,
      wip_max: column.wip,
      count: column.count ?? ids.length,
      wip_count: column.wipCount ?? ids.length,
      over_limit: column.over ?? false,
      estimate: ids.length,
      cards: ids.slice(0, 10).map((id) => w.t.store.getState().tasks.tasks[id] ?? w.rows[id]),
    };
  });
  const total = columns.reduce((sum, column) => sum + column.count, 0);
  const keys = [...new Set(Object.values(w.lanes))];
  return {
    board: boardBody(w),
    sprint: null,
    columns,
    summary: {
      total,
      estimate: total,
      by_category: { todo: columns[0]!.count, inProgress: columns[1]!.count, completed: columns[2]!.count },
      sprint: null,
    },
    readers: [],
    ...(w.swimlane !== 'none' && {
      lanes: keys.map((key) => ({ key, count: Object.values(w.lanes).filter((item) => item === key).length })),
      lanes_total: keys.length,
    }),
  };
}

async function boardWorld(): Promise<BoardWorld> {
  const t = await workWorld(true);
  named(t);
  const key = (number: number) => ({ number, key: { topic_id: TOPIC, number } });
  const rows: Record<string, TaskRow> = {
    [A]: task(t, A, { issue_type: 'story', status: 'todo', ...key(31) }, 'Card form'),
    [B]: task(t, B, { issue_type: 'story', status: 'todo', ...key(32) }, 'Receipt'),
    [C]: task(t, C, { issue_type: 'bug', status: 'inProgress', ...key(33) }, 'Refund'),
  };
  const w: BoardWorld = {
    t,
    rows,
    columns: [
      { id: TODO, statuses: ['todo'], wip: null, ids: [A, B] },
      { id: DOING, statuses: ['inProgress', STATUS], wip: 2, ids: [C] },
      { id: DONE, statuses: ['completed'], wip: null, ids: [] },
    ],
    swimlane: 'none',
    lanes: {},
  };
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({ boards: [boardBody(w)], live: 1, archived: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/boards/${BOARD}/view`, (_body, target) => viewAnswer(w, target));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return w;
}

const VIEW = (w: BoardWorld) => `GET /v1/orgs/${w.t.org}/boards/${BOARD}/view`;
const asked = (w: BoardWorld) =>
  w.t.client.of(VIEW(w)).map((call) => Object.fromEntries(new URLSearchParams(call.target.split('?')[1] ?? '')));
const column = (id: string) => screen.getAllByTestId('board.column').find((item) => item.dataset.column === id)!;
const card = (id: string) => screen.getAllByTestId('board.card').find((item) => item.dataset.task === id)!;
const cards = (id: string) =>
  within(column(id))
    .queryAllByTestId('board.card')
    .map((item) => item.dataset.task);

function Shell() {
  const location = useLocation();
  const [, , org = '', , topic = ''] = location.pathname.split('/');
  const context: TopicViewContext = { org, topic, name: 'Payments', prefix: 'SEC' };
  return (
    <>
      <output hidden data-testid="board.address">
        {location.pathname}
        {location.search}
      </output>
      <Outlet context={context} />
    </>
  );
}

function mountBoard(t: WorkWorld, rest = '', locale: Locale = 'en') {
  const router = createMemoryRouter(
    [
      {
        path: '/o/:org/topics/:topic',
        element: <Shell />,
        children: [
          { path: 'board', element: <BoardScreen /> },
          { path: 'board/columns/:column', element: <BoardColumnScreen /> },
          { path: 'board/lanes', element: <BoardLanesScreen /> },
        ],
      },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
    ],
    { initialEntries: [`/o/${t.org}/topics/${TOPIC}/board${rest}`] },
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

async function opened(w: BoardWorld, rest = '', locale: Locale = 'en') {
  const router = mountBoard(w.t, rest, locale);
  await waitFor(() => expect(screen.getByTestId('board.body')).toHaveAttribute('data-read', 'true'));
  return router;
}

describe('the status board of a topic', () => {
  it("shows the hub's columns, counts, limits and marks, the first cards and the summary", async () => {
    const w = await boardWorld();
    w.columns[1]!.over = true;
    w.columns[1]!.wipCount = 7;
    await opened(w);
    expect(screen.getByTestId('board.head')).toHaveTextContent('Unnamed board of Payments');
    expect(screen.getAllByTestId('board.column').map((item) => item.dataset.column)).toEqual([TODO, DOING, DONE]);
    expect(cards(TODO)).toEqual([A, B]);
    expect(cards(DOING)).toEqual([C]);
    expect(within(column(DONE)).getByTestId('board.column.empty')).toHaveTextContent('No cards');
    // a column without a profile is named by its statuses
    expect(within(column(DOING)).getByTestId('board.column.head')).toHaveTextContent('Begun, In review');
    expect(within(column(TODO)).getByTestId('board.column.count')).toHaveTextContent('2');
    // the mark of the hub's count of every task, never that count itself
    const wip = within(column(DOING)).getByTestId('board.column.wip');
    expect(wip).toHaveTextContent('Over its limit of 2');
    expect(wip).toHaveAttribute('data-over', 'true');
    expect(column(DOING)).not.toHaveTextContent('7');
    expect(within(column(TODO)).queryByTestId('board.column.wip')).toBeNull();
    expect(within(card(A)).getByTestId('board.card.link')).toHaveTextContent(/SEC-31\s*Card form/);
    expect(within(card(A)).getByTestId('board.card.link')).toHaveAttribute('href', `/o/${w.t.org}/t/${A}`);
    expect(screen.getByTestId('board.summary.total')).toHaveTextContent('3');
    expect(screen.getByTestId('board.summary.inProgress')).toHaveTextContent('1');
    // a board that counts tasks shows no second figure of them
    expect(screen.queryByTestId('board.summary.estimate')).toBeNull();
    // the reads name no query and no lane
    expect(asked(w)[0]).not.toHaveProperty('query');
    expect(asked(w)[0]).not.toHaveProperty('lane');
  });

  it('names a board and its columns by its sealed profile, in German as well', async () => {
    const w = await boardWorld();
    putSealed(w.t.store, w.t.org, [
      sealed(w.t.org, 200, BOARD_KIND, BOARD, { name: 'Delivery', columns: { [DOING]: 'Under way' } }),
    ]);
    await opened(w, '', 'de');
    expect(screen.getByTestId('board.head')).toHaveTextContent('Delivery von Payments');
    expect(within(column(DOING)).getByTestId('board.column.head')).toHaveTextContent('Under way');
    expect(within(column(TODO)).getByTestId('board.column.head')).toHaveTextContent('Offen');
  });

  it('leads from a column with more cards than it shows to its full list', async () => {
    const w = await boardWorld();
    w.columns[0]!.count = 14;
    await opened(w);
    const all = within(column(TODO)).getByTestId('board.column.all');
    expect(all).toHaveTextContent('Show all 14');
    expect(all).toHaveAttribute('href', `/o/${w.t.org}/topics/${TOPIC}/board/columns/${TODO}`);
    expect(within(column(DOING)).queryByTestId('board.column.all')).toBeNull();
    // the card below the last one shown is not on the board: the hub places a card only by a task the request names,
    // so "Move down" of the last card shown stays off and says why
    const down = within(card(B)).getByTestId('board.card.down');
    expect(down).toHaveAttribute('aria-disabled', 'true');
    expect(down).toHaveAccessibleName(/is the last card shown: the cards below it are on the full list of the column/);
    // in a column without more cards, the last card simply has no card below it
    expect(within(card(C)).getByTestId('board.card.down')).toHaveAccessibleName(/^Move .* down$/);
  });

  it('says a failed read with "Try again", and reads again', async () => {
    const w = await boardWorld();
    let fail = true;
    w.t.client.on(VIEW(w), (_body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return viewAnswer(w, target);
    });
    mountBoard(w.t);
    expect(await screen.findByTestId('board.read.failed')).toHaveTextContent('The board could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('board.read.reload'));
    await waitFor(() => expect(screen.getByTestId('board.body')).toHaveAttribute('data-read', 'true'));
    expect(cards(TODO)).toEqual([A, B]);
  });
});

describe('moving a card', () => {
  it('moves a card to another column by keyboard: one write of status and place, the pending mark, then the board read again', async () => {
    const w = await boardWorld();
    const answer = held<unknown>();
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => answer.promise);
    await opened(w);
    const handle = within(card(A)).getByTestId('board.card.handle');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    // the card waits at the top of its drop place; the hub's counts stay as they were
    await waitFor(() => expect(cards(DOING)).toEqual([A, C]));
    expect(within(card(A)).getByTestId('board.card.pending')).toBeInTheDocument();
    expect(cards(TODO)).toEqual([B]);
    expect(within(column(TODO)).getByTestId('board.column.count')).toHaveTextContent('2');
    await waitFor(() => expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)).toHaveLength(1));
    // the column's first status a move leads to (none known: its first), and the place before its first card
    expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)[0]!.body).toEqual({
      status: 'inProgress',
      rank: { before_task_id: C },
    });
    const reads = w.t.client.of(VIEW(w)).length;
    w.columns[0]!.ids = [B];
    w.columns[1]!.ids = [A, C];
    await act(async () => answer.resolve({ task: { ...w.rows[A], status: 'inProgress' } }));
    await waitFor(() => expect(within(card(A)).queryByTestId('board.card.pending')).toBeNull());
    expect(w.t.client.of(VIEW(w)).length).toBe(reads + 1);
    expect(within(column(DOING)).getByTestId('board.column.count')).toHaveTextContent('2');
    expect(screen.getByTestId('board.columns.live')).toHaveTextContent('SEC-31 Card form');
    expect(within(card(A)).getByTestId('board.card.handle')).toHaveFocus();
  });

  it('chooses the status a move of the task leads to', async () => {
    const w = await boardWorld();
    // the task's workflow leads from "To do" to its own status "In review" only, not to the default "Begun"
    w.t.client.on(`GET /v1/tasks/${A}/transitions`, () => ({
      task_id: A,
      workflow_id: null,
      status_id: null,
      category: 'todo',
      transitions: [{ transition_id: 't1', to_status_id: STATUS, category: 'inProgress', blocked_by: [] }],
    }));
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => ({ task: w.rows[A] }));
    await opened(w);
    fireEvent.click(within(card(A)).getByTestId('board.card.menu'));
    fireEvent.click(
      within(screen.getByTestId('board.card.menu.list'))
        .getAllByTestId('board.card.menu.item')
        .find((item) => item.dataset.target === DOING)!,
    );
    await waitFor(() => expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)).toHaveLength(1));
    expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)[0]!.body).toEqual({
      status_id: STATUS,
      rank: { before_task_id: C },
    });
  });

  it('moves a card up and down in its column by its rank', async () => {
    const w = await boardWorld();
    w.t.client.on('POST /v1/tasks/rank', () => ({ tasks: [w.rows[A]] }));
    await opened(w);
    expect(within(card(A)).getByTestId('board.card.up')).toHaveAttribute('aria-disabled', 'true');
    expect(within(card(B)).getByTestId('board.card.down')).toHaveAttribute('aria-disabled', 'true');
    const reads = w.t.client.of(VIEW(w)).length;
    fireEvent.click(within(card(A)).getByTestId('board.card.down'));
    await waitFor(() => expect(w.t.client.of('POST /v1/tasks/rank')).toHaveLength(1));
    expect(w.t.client.of('POST /v1/tasks/rank')[0]!.body).toEqual({ task_ids: [A], after_task_id: B });
    await waitFor(() => expect(w.t.client.of(VIEW(w)).length).toBe(reads + 1));
    expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)).toHaveLength(0);
  });

  it("says the hub's refusal in words beside the card at its old place", async () => {
    const w = await boardWorld();
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => {
      throw new HubError('forbidden', 403);
    });
    await opened(w);
    const handle = within(card(A)).getByTestId('board.card.handle');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: ' ' });
    const refused = await screen.findByTestId('board.card.refused');
    expect(card(A)).toContainElement(refused);
    expect(cards(TODO)).toEqual([A, B]);
    expect(refused).toHaveTextContent(/may not/);
  });

  it('on a phone shows the column a moved card waits in and then stands in, and its old column after a refusal', async () => {
    const w = await boardWorld();
    const answer = held<unknown>();
    let refuse = false;
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => {
      if (refuse) throw new HubError('forbidden', 403);
      return answer.promise;
    });
    await opened(w);
    // the one column a phone shows (the others are hidden below `md`)
    const shown = () =>
      screen
        .getAllByTestId('board.column')
        .filter((item) => !item.classList.contains('hidden'))
        .map((item) => item.dataset.column);
    const press = (key: string) => fireEvent.keyDown(within(card(A)).getByTestId('board.card.handle'), { key });
    expect(shown()).toEqual([TODO]);
    within(card(A)).getByTestId('board.card.handle').focus();
    press(' ');
    press('ArrowRight');
    press('Enter');
    // the card waits in "In progress", which the phone shows, so its handle keeps the focus
    await waitFor(() => expect(cards(DOING)).toEqual([A, C]));
    expect(shown()).toEqual([DOING]);
    w.columns[0]!.ids = [B];
    w.columns[1]!.ids = [A, C];
    await act(async () => answer.resolve({ task: { ...w.rows[A], status: 'inProgress' } }));
    await waitFor(() => expect(within(card(A)).queryByTestId('board.card.pending')).toBeNull());
    expect(shown()).toEqual([DOING]);
    expect(within(card(A)).getByTestId('board.card.handle')).toHaveFocus();
    // a move the hub refuses: the card back in "In progress" with the refusal, and that column shown
    refuse = true;
    press(' ');
    press('ArrowRight');
    press('Enter');
    await screen.findByTestId('board.card.refused');
    expect(cards(DOING)).toEqual([A, C]);
    expect(shown()).toEqual([DOING]);
  });

  it('on a phone lets the person choose another column while a refusal stands, and shows the refusal of a card the board no longer shows', async () => {
    const w = await boardWorld();
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => {
      throw new HubError('forbidden', 403);
    });
    await opened(w);
    const shown = () =>
      screen
        .getAllByTestId('board.column')
        .filter((item) => !item.classList.contains('hidden'))
        .map((item) => item.dataset.column);
    const press = (key: string) => fireEvent.keyDown(within(card(A)).getByTestId('board.card.handle'), { key });
    within(card(A)).getByTestId('board.card.handle').focus();
    press(' ');
    press('ArrowRight');
    press('Enter');
    await screen.findByTestId('board.card.refused');
    expect(shown()).toEqual([TODO]);
    // the refusal shows the card's old column once; the switch is the person's again
    fireEvent.click(screen.getByTestId(`board.columns.choice.${DONE}`));
    expect(shown()).toEqual([DONE]);
    expect(screen.getByTestId(`board.columns.choice.${DONE}`)).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(within(card(A)).getByTestId('board.card.refused.dismiss'));
    await waitFor(() => expect(screen.queryByTestId('board.card.refused')).toBeNull());
    // someone else moved the card away meanwhile: the read after the refusal no longer shows it
    w.columns[0]!.ids = [B];
    within(card(A)).getByTestId('board.card.handle').focus();
    press(' ');
    press('ArrowRight');
    press('Enter');
    // the refusal stands above the columns with its "Dismiss", and the switch is the person's
    await waitFor(() => expect(cards(TODO)).toEqual([B]));
    const refused = await screen.findByTestId('board.columns.refused');
    expect(screen.queryByTestId('board.card.refused')).toBeNull();
    expect(refused).toHaveTextContent(/may not/);
    fireEvent.click(screen.getByTestId(`board.columns.choice.${DONE}`));
    expect(shown()).toEqual([DONE]);
    fireEvent.click(within(refused).getByTestId('board.columns.refused.dismiss'));
    await waitFor(() => expect(screen.queryByTestId('board.columns.refused')).toBeNull());
    expect(shown()).toEqual([DONE]);
  });

  it('offers no handle, arrows or menu to a reader who may not write the workgroup of the task', async () => {
    const w = await boardWorld();
    putTasks(w.t.store, [{ ...w.rows[A], wg_id: '0190f000-0000-7000-8000-0000000000f9' } as TaskRow]);
    w.rows[A] = w.t.store.getState().tasks.tasks[A]!;
    await opened(w);
    expect(within(card(A)).getByTestId('board.card.link')).toBeInTheDocument();
    for (const id of ['board.card.handle', 'board.card.up', 'board.card.menu']) {
      expect(within(card(A)).queryByTestId(id)).toBeNull();
    }
    expect(within(card(B)).getByTestId('board.card.handle')).toBeInTheDocument();
  });
});

describe('the swimlanes of a board', () => {
  it('shows the lanes closed with their counts, and reads a lane when it is opened', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high', [B]: 'none', [C]: 'high' });
    await opened(w);
    expect(screen.queryAllByTestId('board.card')).toHaveLength(0);
    const lanes = screen.getAllByTestId('board.lane.item');
    expect(lanes.map((item) => item.dataset.lane)).toEqual(['high', 'none']);
    expect(lanes[0]).toHaveTextContent('High');
    expect(lanes[0]).toHaveTextContent('2 cards');
    expect(lanes[1]).toHaveTextContent('No urgency');
    fireEvent.click(within(lanes[0]!).getByTestId('board.lane.toggle'));
    await waitFor(() => expect(within(lanes[0]!).getAllByTestId('board.card')).toHaveLength(2));
    expect(asked(w).at(-1)).toMatchObject({ lane: 'high' });
  });

  it('names the lanes of an assignee swimlane by the person, and one card in the singular', async () => {
    const w = await boardWorld();
    w.swimlane = 'assignee';
    Object.assign(w.lanes, { [A]: w.t.me.id, [B]: w.t.me.id, [C]: 'none' });
    await opened(w);
    const lanes = screen.getAllByTestId('board.lane.item');
    expect(lanes.map((item) => item.dataset.lane)).toEqual([w.t.me.id, 'none']);
    expect(lanes[0]).toHaveTextContent('Ada Lovelace');
    expect(lanes[0]).toHaveTextContent('2 cards');
    expect(lanes[1]).toHaveTextContent('Nobody');
    expect(lanes[1]).toHaveTextContent('1 card');
    expect(lanes[1]).not.toHaveTextContent('1 cards');
  });

  it('keeps every figure right when two moves in two lanes run side by side', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high', [B]: 'none', [C]: 'high' });
    const first = held<unknown>();
    const second = held<unknown>();
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => first.promise);
    w.t.client.on(`PUT /v1/tasks/${B}/fields`, () => second.promise);
    await opened(w);
    for (const item of screen.getAllByTestId('board.lane.item')) {
      fireEvent.click(within(item).getByTestId('board.lane.toggle'));
    }
    await waitFor(() => expect(screen.getAllByTestId('board.card')).toHaveLength(3));
    for (const id of [A, B]) {
      const handle = within(card(id)).getByTestId('board.card.handle');
      handle.focus();
      fireEvent.keyDown(handle, { key: ' ' });
      fireEvent.keyDown(handle, { key: 'ArrowRight' });
      fireEvent.keyDown(handle, { key: 'Enter' });
    }
    await waitFor(() => expect(w.t.client.of(`PUT /v1/tasks/${B}/fields`)).toHaveLength(1));
    expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)).toHaveLength(1);
    // the second write is answered first, then the first: every part read after the last answer shows the hub's state
    w.columns[0]!.ids = [A];
    w.columns[1]!.ids = [B, C];
    await act(async () => second.resolve({ task: { ...w.rows[B], status: 'inProgress' } }));
    w.columns[0]!.ids = [];
    w.columns[1]!.ids = [A, B, C];
    await act(async () => first.resolve({ task: { ...w.rows[A], status: 'inProgress' } }));
    await waitFor(() => expect(screen.queryAllByTestId('board.card.pending')).toHaveLength(0));
    await waitFor(() => {
      const heads = screen.getAllByTestId('board.column.head');
      const count = (id: string) =>
        heads.find((head) => head.dataset.column === id)!.querySelector('[data-testid="board.column.count"]')!
          .textContent;
      expect(count(TODO)).toBe('0');
      expect(count(DOING)).toBe('3');
    });
    const lanes = screen.getAllByTestId('board.lane.item');
    expect(
      within(lanes[0]!)
        .getAllByTestId('board.card')
        .map((item) => item.dataset.task),
    ).toEqual([A, C]);
    expect(
      within(lanes[1]!)
        .getAllByTestId('board.card')
        .map((item) => item.dataset.task),
    ).toEqual([B]);
  });

  it('shows one lane as the board with ?lane=, and every lane again on request', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high', [B]: 'none', [C]: 'high' });
    await opened(w, '?lane=none');
    expect(screen.getByTestId('board.lane')).toHaveTextContent('No urgency');
    expect(cards(TODO)).toEqual([B]);
    expect(asked(w)[0]).toMatchObject({ lane: 'none' });
    fireEvent.click(screen.getByTestId('board.lane.all'));
    await waitFor(() => expect(screen.getAllByTestId('board.lane.item')).toHaveLength(2));
    expect(screen.getByTestId('board.address')).not.toHaveTextContent('lane=');
  });
});

describe('the quick filters of a board', () => {
  it('applies the ones switched on as one query of the hub, and says when one cannot be applied', async () => {
    const w = await boardWorld();
    putSealed(w.t.store, w.t.org, [
      sealed(w.t.org, 200, BOARD_KIND, BOARD, {
        name: 'Delivery',
        quick_filters: [
          { id: F1, name: 'Still to do', query: 'status = todo', pinned: true },
          { id: F2, name: 'Rotations', query: 'title ~ rot' },
        ],
      }),
    ]);
    await opened(w);
    const pinned = screen.getAllByTestId('board.filter').find((item) => item.dataset.filter === F1)!;
    expect(pinned).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('board.filters.more')).toHaveTextContent('More filters (1)');
    fireEvent.click(pinned);
    const tree = JSON.stringify({ where: { field: 'status', op: '=', value: 'todo' } });
    await waitFor(() => expect(asked(w).some((ask) => ask.query === tree)).toBe(true));
    expect(screen.getByTestId('board.address')).toHaveTextContent(`qf=${F1}`);
    expect(pinned).toHaveAttribute('aria-pressed', 'true');
    // a filter with a part only the browser could evaluate is not applied to the hub's figures
    fireEvent.click(screen.getAllByTestId('board.filter').find((item) => item.dataset.filter === F2)!);
    const notice = await screen.findByTestId('board.filters.refused');
    expect(notice).toHaveAttribute('data-reason', 'client');
    await waitFor(() => expect(asked(w).at(-1)!.query).toBeUndefined());
    // the switches stay the choice of the address (pressed, so a press switches them off), marked as not applied and
    // described by the notice that says why
    const rotations = screen.getAllByTestId('board.filter').find((item) => item.dataset.filter === F2)!;
    for (const item of [pinned, rotations]) {
      expect(item).toHaveAttribute('aria-pressed', 'true');
      expect(item).toHaveAttribute('data-applied', 'false');
      expect(item).toHaveAttribute('aria-describedby', notice.id);
    }
    expect(notice.id).not.toBe('');
    fireEvent.click(rotations);
    await waitFor(() => expect(screen.queryByTestId('board.filters.refused')).toBeNull());
    expect(pinned).toHaveAttribute('data-applied', 'true');
    expect(pinned).not.toHaveAttribute('aria-describedby');
  });
});

describe('the full list of a column and the list of the lanes', () => {
  it('ignores a lane in the address of a board without a swimlane, as the board does', async () => {
    const w = await boardWorld();
    const CARDS = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`;
    w.t.client.on(CARDS, () => ({ tasks: [w.rows[A]], readers: [], next_cursor: null, total: 1 }));
    mountBoard(w.t, `/columns/${TODO}?lane=none`);
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(1));
    // the hub refuses `lane` for a board without a swimlane (400, pointer /lane)
    expect(w.t.client.of(CARDS).every((call) => !call.target.includes('lane='))).toBe(true);
    expect(screen.getByRole('link', { name: 'Back to the board' })).toHaveAttribute(
      'href',
      `/o/${w.t.org}/topics/${TOPIC}/board`,
    );
  });

  it("reads a column's cards page by page and leads back to the board", async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`, (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      return cursor === null
        ? { tasks: [w.rows[A]], readers: [], next_cursor: 'c1', total: 2 }
        : { tasks: [w.rows[B]], readers: [], next_cursor: null, total: 2 };
    });
    mountBoard(w.t, `/columns/${TODO}?lane=none`);
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(1));
    expect(screen.getByTestId('board.page.link')).toHaveTextContent(/SEC-31\s*Card form/);
    readOn('board.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(2));
    // the lane narrows the column: no number of its cards read
    expect(screen.queryByTestId('board.page.count')).toBeNull();
    const targets = w.t.client.of(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`);
    expect(new URLSearchParams(targets[0]!.target.split('?')[1]).get('lane')).toBe('none');
    expect(new URLSearchParams(targets[1]!.target.split('?')[1]).get('cursor')).toBe('c1');
    expect(screen.getByRole('link', { name: 'Back to the board' })).toHaveAttribute(
      'href',
      `/o/${w.t.org}/topics/${TOPIC}/board?lane=none`,
    );
  });

  it('lists the lanes with their counts, each leading to its lane on the board', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, () => ({
      lanes: [
        { key: 'urgent', count: 3 },
        { key: 'none', count: 1 },
      ],
      next_cursor: null,
      total: 2,
    }));
    mountBoard(w.t, '/lanes');
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(2));
    const links = screen.getAllByTestId('board.lanes.link');
    expect(links[0]).toHaveTextContent('Urgent');
    expect(links[0]).toHaveAttribute('href', `/o/${w.t.org}/topics/${TOPIC}/board?lane=urgent`);
    expect(screen.getAllByTestId('board.lanes.count')[0]).toHaveTextContent('3 cards');
    expect(screen.getAllByTestId('board.lanes.count')[1]).toHaveTextContent(/^1 card$/);
  });

  it('names the lanes of an epic: a stored epic and a read one by key and title, read once, and one the reader cannot read with nothing of it', async () => {
    const w = await boardWorld();
    w.swimlane = 'epic';
    const STORED = '0190f000-0000-7000-8000-00000000e0e1';
    const READ = '0190f000-0000-7000-8000-00000000e0e2';
    const HIDDEN = '0190f000-0000-7000-8000-00000000e0e3';
    // the board's lanes name the same epics
    Object.assign(w.lanes, { [A]: STORED, [B]: READ, [C]: HIDDEN });
    task(w.t, STORED, { issue_type: 'epic', number: 40, key: { topic_id: TOPIC, number: 40 } }, 'Checkout');
    // the epic the hub answers on request, its title known; the store does not hold its row yet
    const readRow = taskRow(w.t, {
      task_id: READ,
      topic_id: TOPIC,
      issue_type: 'epic',
      number: 41,
      key: { topic_id: TOPIC, number: 41 },
    });
    titled(w.t, READ, 'Onboarding');
    const answer = held<unknown>();
    w.t.client.on(`GET /v1/tasks/${READ}`, () => answer.promise);
    w.t.client.on(`GET /v1/tasks/${HIDDEN}`, () => {
      throw new HubError('forbidden', 403);
    });
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, () => ({
      lanes: [
        { key: STORED, count: 2 },
        { key: READ, count: 1 },
        { key: HIDDEN, count: 1 },
        { key: 'none', count: 1 },
      ],
      next_cursor: null,
      total: 4,
    }));
    // the list of the lanes opened directly: no other page of the board loaded its texts before
    mountBoard(w.t, '/lanes');
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(4));
    const links = () => screen.getAllByTestId('board.lanes.link');
    expect(links()[0]).toHaveTextContent('SEC-40 Checkout');
    expect(links()[1]).toHaveTextContent('Loading the epic …');
    expect(links()[3]).toHaveTextContent('No epic');
    expect(await screen.findByText('An epic you cannot open')).toBeInTheDocument();
    expect(links()[2]).toHaveTextContent(/^An epic you cannot open$/);
    await act(async () => answer.resolve({ task: readRow, sessions: [] }));
    await waitFor(() => expect(links()[1]).toHaveTextContent('SEC-41 Onboarding'));
    // each epic is read once for the sign-in, a failed one never again
    fireEvent.click(screen.getByRole('link', { name: 'Back to the board' }));
    await waitFor(() => expect(screen.getByTestId('board.body')).toHaveAttribute('data-read', 'true'));
    const lanes = screen.getAllByTestId('board.lane.item');
    expect(lanes.map((item) => item.dataset.lane)).toEqual([STORED, READ, HIDDEN]);
    expect(lanes[1]).toHaveTextContent('SEC-41 Onboarding');
    expect(lanes[2]).toHaveTextContent('An epic you cannot open');
    expect(w.t.client.of(`GET /v1/tasks/${READ}`)).toHaveLength(1);
    expect(w.t.client.of(`GET /v1/tasks/${HIDDEN}`)).toHaveLength(1);
    expect(w.t.client.of(`GET /v1/tasks/${STORED}`)).toHaveLength(0);
  });

  it('says on both lists that the quick filters are not applied, as the board does', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    putSealed(w.t.store, w.t.org, [
      sealed(w.t.org, 200, BOARD_KIND, BOARD, {
        name: 'Delivery',
        quick_filters: [{ id: F2, name: 'Rotations', query: 'title ~ rot', pinned: true }],
      }),
    ]);
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`, () => ({
      tasks: [w.rows[A], w.rows[B]],
      readers: [],
      next_cursor: null,
      total: 2,
    }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, () => ({
      lanes: [{ key: 'high', count: 2 }],
      next_cursor: null,
      total: 1,
    }));
    const first = mountBoard(w.t, `/columns/${TODO}?qf=${F2}`);
    expect(await screen.findByTestId('board.filters.refused')).toHaveAttribute('data-reason', 'client');
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(2));
    expect(screen.getByTestId('board.page.intro')).toContainElement(screen.getByTestId('board.filters.refused'));
    first.dispose();
    cleanup();
    mountBoard(w.t, `/lanes?qf=${F2}`);
    expect(await screen.findByTestId('board.filters.refused')).toHaveAttribute('data-reason', 'client');
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(1));
    expect(screen.getByTestId('board.lanes.page.intro')).toContainElement(screen.getByTestId('board.filters.refused'));
  });

  it('opened directly with quick filters, reads both lists only once the filters are read, and only with them', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    const tree = JSON.stringify({ where: { field: 'status', op: '=', value: 'todo' } });
    const filtered = (target: string) => new URLSearchParams(target.split('?')[1]).get('query') === tree;
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`, (_body, target) => ({
      tasks: filtered(target) ? [w.rows[A]] : [w.rows[A], w.rows[B]],
      readers: [],
      next_cursor: null,
      total: filtered(target) ? 1 : 2,
    }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, (_body, target) => ({
      lanes: filtered(target)
        ? [{ key: 'high', count: 1 }]
        : [
            { key: 'high', count: 2 },
            { key: 'none', count: 1 },
          ],
      next_cursor: null,
      total: filtered(target) ? 1 : 2,
    }));
    // the read of the boards' profiles waits until the test answers it; the profile arrives with its answer
    const profile = sealed(w.t.org, 200, BOARD_KIND, BOARD, {
      name: 'Delivery',
      quick_filters: [{ id: F1, name: 'Still to do', query: 'status = todo', pinned: true }],
    });
    const open = async (rest: string, list: string) => {
      const answer = held<unknown>();
      w.t.client.on(`GET /v1/scopes/${w.t.org}/events`, (_body, target) =>
        target.includes(BOARD_KIND) ? answer.promise : { events: [], next_before: null, head: 0 },
      );
      const router = mountBoard(w.t, rest);
      await waitFor(() =>
        expect(w.t.client.of(`GET /v1/orgs/${w.t.org}/topics/${TOPIC}/boards`).length).toBeGreaterThan(0),
      );
      await act(async () => {
        putSealed(w.t.store, w.t.org, [profile]);
        answer.resolve({ events: [], next_before: null, head: 0 });
      });
      await waitFor(() => expect(w.t.client.of(list).length).toBeGreaterThan(0));
      return router;
    };
    const CARDS = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`;
    const first = await open(`/columns/${TODO}?qf=${F1}`, CARDS);
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(1));
    expect(screen.getAllByTestId('board.page.item').map((item) => item.dataset.task)).toEqual([A]);
    expect(screen.queryByTestId('board.page.count')).toBeNull();
    expect(w.t.client.of(CARDS).every((call) => filtered(call.target))).toBe(true);
    first.dispose();
    cleanup();
    const LANES = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`;
    await open(`/lanes?qf=${F1}`, LANES);
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(1));
    expect(screen.getByTestId('board.lanes.count')).toHaveTextContent(/^1 card$/);
    expect(w.t.client.of(LANES).every((call) => filtered(call.target))).toBe(true);
  });
});

describe('with the switch off', () => {
  it('is no view of a topic, and the overview names its board as before', async () => {
    expect(topicViews().find((view) => view.id === 'board')).toMatchObject({ path: 'board', order: 10 });
    expect(servedViews(topicViews(), () => false).map((view) => view.id)).not.toContain('board');
    expect(servedViews(topicViews(), (feature) => feature === WORK_MANAGEMENT).map((view) => view.id)).toContain(
      'board',
    );
    const off = await workWorld(false);
    const first = mountWork(off, <ViewSwitch value="board" onChange={() => undefined} />);
    expect(screen.getByTestId('tasks.mode.board')).toHaveTextContent('Board');
    first.unmount();
    const on = await workWorld(true);
    mountWork(on, <ViewSwitch value="board" onChange={() => undefined} />);
    expect(screen.getByTestId('tasks.mode.board')).toHaveTextContent('Situation board');
  });
});

describe('the boards of a topic', () => {
  const OTHER = '0190f000-0000-7000-8000-00000000b002';
  const BOARDS = (w: BoardWorld) => `GET /v1/orgs/${w.t.org}/topics/${TOPIC}/boards`;

  it('chooses another board by its name; the lane, the sprint and the quick filters of the board before go', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high' });
    const other = { ...boardBody(w), board_id: OTHER, computed: true };
    w.t.client.on(BOARDS(w), () => ({ boards: [boardBody(w), other], live: 2, archived: 0 }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${OTHER}/view`, (_body, target) => ({
      ...viewAnswer(w, target),
      board: other,
    }));
    putSealed(w.t.store, w.t.org, [sealed(w.t.org, 200, BOARD_KIND, BOARD, { name: 'Delivery' })]);
    await opened(w, `?board=${BOARD}&lane=high&qf=${F1}&sprint=s1`);
    const choice = screen.getByTestId('board.choice') as HTMLSelectElement;
    expect(choice).toHaveAccessibleName('Board');
    // the profile's name, and the client's name of the board the hub computes
    expect([...choice.options].map((option) => [option.value, option.textContent])).toEqual([
      [BOARD, 'Delivery'],
      [OTHER, 'Board'],
    ]);
    expect(choice).toHaveValue(BOARD);
    // with several boards the way to the backlog names the one shown
    expect(screen.getByTestId('board.backlog')).toHaveAttribute('href', expect.stringContaining(BOARD));
    fireEvent.change(choice, { target: { value: OTHER } });
    await waitFor(() =>
      expect(screen.getByTestId('board.address').textContent).toBe(
        `/o/${w.t.org}/topics/${TOPIC}/board?board=${OTHER}`,
      ),
    );
    await waitFor(() => expect(screen.getByTestId('board')).toHaveAttribute('data-board', OTHER));
    expect(screen.getByTestId('board.head')).toHaveTextContent('Board of Payments');
  });

  it('says a failed read of the boards on the board and on both lists, and "Try again" reads them again', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    let fail = true;
    w.t.client.on(BOARDS(w), () => {
      if (fail) throw new HubError('unavailable', 503);
      return { boards: [boardBody(w)], live: 1, archived: 0 };
    });
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`, () => ({
      tasks: [w.rows[A]],
      readers: [],
      next_cursor: null,
      total: 1,
    }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, () => ({
      lanes: [{ key: 'high', count: 2 }],
      next_cursor: null,
      total: 1,
    }));
    const board = mountBoard(w.t);
    expect(screen.getByTestId('board.boards.loading')).toHaveTextContent('Loading the board …');
    expect(await screen.findByTestId('board.boards.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('board.head')).toHaveTextContent('Board of Payments');
    fail = false;
    fireEvent.click(screen.getByTestId('board.boards.reload'));
    await waitFor(() => expect(screen.getByTestId('board.body')).toHaveAttribute('data-read', 'true'));
    board.dispose();
    cleanup();
    fail = true;
    const cardsOf = mountBoard(w.t, `/columns/${TODO}`);
    expect(await screen.findByTestId('board.page.failed')).toHaveTextContent('The board could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('board.page.retry'));
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(1));
    expect(screen.queryByTestId('board.page.failed')).toBeNull();
    cardsOf.dispose();
    cleanup();
    fail = true;
    mountBoard(w.t, '/lanes');
    expect(await screen.findByTestId('board.lanes.failed')).toHaveTextContent('The board could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('board.lanes.retry'));
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(1));
    expect(screen.queryByTestId('board.lanes.failed')).toBeNull();
  });
});

describe('a list of the board whose read fails', () => {
  /** A hub that pages `path` by one entry and refuses the read while `broken` names its cursor ('' the first page). */
  function paging(w: BoardWorld, path: string, page: (cursor: string | null) => Record<string, unknown>) {
    const state = { broken: null as string | null };
    w.t.client.on(path, (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      if (state.broken === (cursor ?? '')) throw new HubError('unavailable', 503);
      return { ...page(cursor), next_cursor: cursor === null ? 'c1' : null, total: 2 };
    });
    const cursors = () =>
      w.t.client.of(path).map((call) => new URLSearchParams(call.target.split('?')[1]).get('cursor'));
    return { state, cursors };
  }

  it('keeps the cards read before, says the failed page above them and reads that page again', async () => {
    const w = await boardWorld();
    const { state, cursors } = paging(w, `GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`, (cursor) => ({
      tasks: [w.rows[cursor === null ? A : B]],
      readers: [],
    }));
    state.broken = '';
    mountBoard(w.t, `/columns/${TODO}`);
    // before the first page the failure is the list's only content
    fireEvent.click(await screen.findByTestId('board.page.retry'));
    await waitFor(() => expect(cursors()).toEqual([null, null]));
    await screen.findByTestId('board.page.retry');
    state.broken = 'c1';
    fireEvent.click(screen.getByTestId('board.page.retry'));
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(1));
    readOn('board.page.rows');
    const failed = await screen.findByTestId('board.page.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('board.page.intro')).toContainElement(failed);
    expect(screen.getAllByTestId('board.page.item').map((item) => item.dataset.task)).toEqual([A]);
    state.broken = null;
    readOn('board.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(2));
    expect(screen.queryByTestId('board.page.failed')).toBeNull();
    expect(cursors()).toEqual([null, null, null, 'c1', 'c1']);
  });

  it('keeps the lanes read before, says the failed page above them and reads that page again', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    const { state, cursors } = paging(w, `GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, (cursor) => ({
      lanes: [{ key: cursor === null ? 'urgent' : 'none', count: 1 }],
    }));
    state.broken = '';
    mountBoard(w.t, '/lanes');
    await screen.findByTestId('board.lanes.retry');
    state.broken = 'c1';
    fireEvent.click(screen.getByTestId('board.lanes.retry'));
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(1));
    readOn('board.lanes.page.rows');
    const failed = await screen.findByTestId('board.lanes.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('board.lanes.page.intro')).toContainElement(failed);
    expect(screen.getAllByTestId('board.lanes.item').map((item) => item.dataset.lane)).toEqual(['urgent']);
    state.broken = null;
    readOn('board.lanes.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(2));
    expect(screen.queryByTestId('board.lanes.failed')).toBeNull();
    expect(cursors()).toEqual([null, null, 'c1', 'c1']);
  });

  it('says that a column has no cards and a board no lanes', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    const empty = { readers: [], next_cursor: null, total: 0 };
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`, () => ({ ...empty, tasks: [] }));
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, () => ({ ...empty, lanes: [] }));
    const first = mountBoard(w.t, `/columns/${TODO}`);
    expect(screen.getByTestId('board.page.empty')).toHaveTextContent('Loading the board …');
    await waitFor(() => expect(screen.getByTestId('board.page.empty')).toHaveAttribute('data-state', 'ready'));
    expect(screen.getByTestId('board.page.empty')).toHaveTextContent('No cards');
    first.dispose();
    cleanup();
    mountBoard(w.t, '/lanes');
    expect(screen.getByTestId('board.lanes.empty')).toHaveTextContent('Loading the board …');
    await waitFor(() => expect(screen.getByTestId('board.lanes.empty')).toHaveAttribute('data-state', 'ready'));
    expect(screen.getByTestId('board.lanes.empty')).toHaveTextContent('This board has no lanes.');
  });
});

describe('what a board counts and names', () => {
  it('shows the estimate of a board that counts story points or time beside its tasks', async () => {
    for (const [unit, label, estimate, value] of [
      ['points', 'Story points', 13, '13'],
      ['time', 'Remaining time', 5400, '1h 30m'],
    ] as const) {
      const w = await boardWorld();
      const body = { ...boardBody(w), estimate_unit: unit };
      w.t.client.on(`GET /v1/orgs/${w.t.org}/topics/${TOPIC}/boards`, () => ({ boards: [body], live: 1, archived: 0 }));
      w.t.client.on(VIEW(w), (_body, target) => {
        const answer = viewAnswer(w, target);
        return { ...answer, board: body, summary: { ...(answer.summary as object), estimate } };
      });
      await opened(w);
      expect(screen.getByTestId('board.summary.estimate')).toHaveTextContent(label);
      expect(screen.getByTestId('board.summary.estimate')).toHaveTextContent(value);
      cleanup();
    }
  });

  it('says that a board with a swimlane has no cards, and leads to every lane when it shows only some', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    await opened(w);
    expect(screen.getByTestId('board.empty')).toHaveTextContent('This board has no cards yet.');
    expect(screen.queryByTestId('board.lanes.all')).toBeNull();
    cleanup();
    Object.assign(w.lanes, { [A]: 'high' });
    w.t.client.on(VIEW(w), (_body, target) => ({ ...viewAnswer(w, target), lanes_total: 60 }));
    await opened(w);
    expect(screen.getByTestId('board.lanes.all')).toHaveTextContent('Show all 60 lanes');
    expect(screen.getByTestId('board.lanes.all')).toHaveAttribute('href', `/o/${w.t.org}/topics/${TOPIC}/board/lanes`);
  });

  it('names a column by a status without a readable name as such, and a card by its person or its loading title', async () => {
    const w = await boardWorld();
    const NAMELESS = '0190f000-0000-7000-8000-00000000f1ff';
    const D = '0190f000-0000-7000-8000-0000000000a4';
    w.columns[2] = { ...w.columns[2]!, statuses: [NAMELESS] };
    const untitled = taskRow(w.t, { task_id: D, topic_id: TOPIC, status: 'completed', assignee_id: w.t.me.id });
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${DONE}/cards`, () => ({
      tasks: [untitled],
      readers: [],
      next_cursor: null,
      total: 1,
    }));
    await opened(w);
    expect(within(column(DONE)).getByTestId('board.column.head')).toHaveTextContent('Status without a name');
    cleanup();
    mountBoard(w.t, `/columns/${DONE}`);
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(1));
    expect(screen.getByTestId('board.page.row')).toHaveTextContent('Ada Lovelace');
    expect(screen.getByTestId('board.page.link')).toHaveTextContent('Loading title');
  });
});

/** The view of the board with some of its answer changed. */
const changedView = (w: BoardWorld, change: (answer: Record<string, unknown>) => Record<string, unknown>) =>
  w.t.client.on(VIEW(w), (_body, target) => {
    const answer = viewAnswer(w, target);
    return { ...answer, ...change(answer) };
  });
const listed = (w: BoardWorld, boards: Record<string, unknown>[]) =>
  w.t.client.on(`GET /v1/orgs/${w.t.org}/topics/${TOPIC}/boards`, () => ({ boards, live: boards.length, archived: 0 }));
const columnsOf = (answer: Record<string, unknown>) => answer.columns as Record<string, unknown>[];

describe('a board read again while something else goes on', () => {
  it('writes nothing of a read whose address was left, whether it was answered or failed', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high', [B]: 'none', [C]: 'high' });
    const reads = [held<unknown>(), held<unknown>()];
    w.t.client.on(VIEW(w), (_body, target) =>
      target.includes('lane=') ? viewAnswer(w, target) : reads.shift()!.promise,
    );
    const [answered, failed] = [...reads];
    for (const end of [
      () => answered!.resolve(viewAnswer(w, '')),
      () => failed!.reject(new HubError('unavailable', 503)),
    ]) {
      const router = mountBoard(w.t);
      await waitFor(() => expect(screen.getByTestId('board.body')).toHaveAttribute('data-read', 'false'));
      await act(() => router.navigate(`/o/${w.t.org}/topics/${TOPIC}/board?lane=none`));
      await waitFor(() => expect(cards(TODO)).toEqual([B]));
      await act(async () => end());
      expect(cards(TODO)).toEqual([B]);
      expect(cards(DOING)).toEqual([]);
      expect(screen.queryByTestId('board.stale.failed')).toBeNull();
      cleanup();
    }
  });

  it('keeps a card at its drop place while one part shows it there already and another is still being read', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high', [B]: 'none', [C]: 'high' });
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => ({ task: { ...w.rows[A], status: 'inProgress' } }));
    let slow: ReturnType<typeof held<unknown>> | null = null;
    w.t.client.on(VIEW(w), (_body, target) =>
      slow !== null && target.includes('lane=none') ? slow.promise : viewAnswer(w, target),
    );
    await opened(w);
    for (const item of screen.getAllByTestId('board.lane.item')) {
      fireEvent.click(within(item).getByTestId('board.lane.toggle'));
    }
    await waitFor(() => expect(screen.getAllByTestId('board.card')).toHaveLength(3));
    slow = held<unknown>();
    w.columns[0]!.ids = [B];
    w.columns[1]!.ids = [C, A];
    const press = (key: string) => fireEvent.keyDown(within(card(A)).getByTestId('board.card.handle'), { key });
    press(' ');
    press('ArrowRight');
    press('Enter');
    const lane = screen.getAllByTestId('board.lane.item')[0]!;
    const shown = () =>
      within(lane)
        .getAllByTestId('board.card')
        .map((item) => item.dataset.task);
    // the lane read again holds the card where the hub put it, and only once
    await waitFor(() => expect(shown()).toEqual([C, A]));
    expect(within(card(A)).getByTestId('board.card.pending')).toBeInTheDocument();
    await act(async () => slow!.resolve(viewAnswer(w, '?lane=none')));
    await waitFor(() => expect(within(card(A)).queryByTestId('board.card.pending')).toBeNull());
    expect(shown()).toEqual([C, A]);
  });

  it('refuses a drop on a column that went meanwhile, and a phone shows the first column in place of a gone one', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high', [B]: 'none', [C]: 'high' });
    const write = held<unknown>();
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => write.promise);
    await opened(w);
    for (const item of screen.getAllByTestId('board.lane.item')) {
      fireEvent.click(within(item).getByTestId('board.lane.toggle'));
    }
    await waitFor(() => expect(screen.getAllByTestId('board.card')).toHaveLength(3));
    const press = (id: string, key: string) =>
      fireEvent.keyDown(within(card(id)).getByTestId('board.card.handle'), { key });
    press(A, ' ');
    press(A, 'ArrowRight');
    press(A, 'Enter');
    const lane = screen.getAllByTestId('board.lane.item')[1]!;
    fireEvent.click(within(lane).getByTestId(`board.lane.columns.choice.${DOING}`));
    press(B, ' ');
    press(B, 'ArrowRight');
    // someone archived the column the card is over; the first move's reads show the board without it
    changedView(w, (answer) => ({ columns: columnsOf(answer).filter((item) => item.column_id !== DOING) }));
    await act(async () => write.resolve({ task: w.rows[A] }));
    await waitFor(() => expect(within(lane).getAllByTestId('board.column')).toHaveLength(2));
    const shown = within(lane)
      .getAllByTestId('board.column')
      .filter((item) => !item.classList.contains('hidden'));
    expect(shown.map((item) => item.dataset.column)).toEqual([TODO]);
    press(B, 'Enter');
    expect(await within(lane).findByTestId('board.card.refused')).toBeInTheDocument();
    expect(card(B)).toContainElement(within(lane).getByTestId('board.card.refused'));
    expect(w.t.client.of(`PUT /v1/tasks/${B}/fields`)).toHaveLength(0);
  });

  it('says a refusal without the title of a task the store no longer holds', async () => {
    const w = await boardWorld();
    const write = held<unknown>();
    w.t.client.on(`PUT /v1/tasks/${A}/fields`, () => write.promise);
    await opened(w);
    const press = (key: string) => fireEvent.keyDown(within(card(A)).getByTestId('board.card.handle'), { key });
    press(' ');
    press('ArrowRight');
    press('Enter');
    expect(screen.getByTestId('board.columns.live')).toHaveTextContent('Card form');
    await waitFor(() => expect(w.t.client.of(`PUT /v1/tasks/${A}/fields`)).toHaveLength(1));
    // a sign-out empties the store while the move waits
    w.t.client.on(VIEW(w), () => {
      throw new HubError('unauthorized', 401);
    });
    await act(async () => {
      w.t.store.reset();
      write.reject(new HubError('forbidden', 403));
    });
    await waitFor(() => expect(screen.getByTestId('board.columns.live')).toHaveTextContent('Loading title'));
    expect(screen.getByTestId('board.columns.live')).not.toHaveTextContent('Card form');
  });

  it('says a failed read of a lane, and "Try again" reads it again', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    Object.assign(w.lanes, { [A]: 'high' });
    let fail = true;
    w.t.client.on(VIEW(w), (_body, target) => {
      if (fail && target.includes('lane=')) throw new HubError('unavailable', 503);
      return viewAnswer(w, target);
    });
    await opened(w);
    fireEvent.click(screen.getByTestId('board.lane.toggle'));
    expect(await screen.findByTestId('board.lane.read.failed')).toHaveTextContent('The lane could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('board.lane.read.reload'));
    await waitFor(() => expect(cards(TODO)).toEqual([A]));
  });

  it('says that a board has no columns', async () => {
    const w = await boardWorld();
    changedView(w, () => ({ columns: [] }));
    await opened(w);
    expect(screen.getByTestId('board.no-columns')).toHaveTextContent('This board has no columns.');
  });
});

describe('the cards of a board', () => {
  it('names the person of a card and moves a card up by its rank; the arrow of the first card does nothing', async () => {
    const w = await boardWorld();
    w.rows[A] = { ...w.rows[A], assignee_id: w.t.me.id } as TaskRow;
    putTasks(w.t.store, [w.rows[A]!]);
    w.t.client.on('POST /v1/tasks/rank', () => ({ tasks: [w.rows[B]] }));
    await opened(w);
    expect(card(A)).toHaveTextContent('Ada Lovelace');
    expect(card(B)).not.toHaveTextContent('Ada Lovelace');
    fireEvent.click(within(card(A)).getByTestId('board.card.up'));
    expect(w.t.client.of('POST /v1/tasks/rank')).toHaveLength(0);
    fireEvent.click(within(card(B)).getByTestId('board.card.up'));
    expect(screen.getByTestId('board.columns.live')).toHaveTextContent('SEC-31 Card form');
    await waitFor(() => expect(w.t.client.of('POST /v1/tasks/rank')).toHaveLength(1));
    expect(w.t.client.of('POST /v1/tasks/rank')[0]!.body).toEqual({ task_ids: [B], before_task_id: A });
  });
});

describe('the sprint of a Scrum board', () => {
  const S1 = '0190f000-0000-7000-8000-00000000c0a1';
  const S2 = '0190f000-0000-7000-8000-00000000c0a2';
  const scrum = (w: BoardWorld) => ({ ...boardBody(w), mode: 'scrum' });
  const SPRINTS = (w: BoardWorld) => `GET /v1/orgs/${w.t.org}/boards/${BOARD}/sprints`;
  const noSprints = () => ({ sprints: [], next_before: null, total: 0 });

  it('says that there is none, that one is active, or that the sprints could not be read', async () => {
    const w = await boardWorld();
    listed(w, [scrum(w)]);
    w.t.client.on(SPRINTS(w), noSprints);
    changedView(w, () => ({ board: scrum(w) }));
    await opened(w);
    expect(screen.getByTestId('board.sprint')).toHaveTextContent('This Scrum board has no active sprint.');
    expect(screen.queryByTestId('board.sprints.failed')).toBeNull();
    cleanup();
    changedView(w, () => ({ board: scrum(w), sprint: { sprint_id: S1 } }));
    w.t.client.on(SPRINTS(w), () => {
      throw new HubError('unavailable', 503);
    });
    await opened(w);
    expect(screen.getByTestId('board.sprint')).toHaveTextContent('This Scrum board shows its active sprint.');
    const failed = await screen.findByTestId('board.sprints.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The sprints of this board could not be read');
  });

  it('names the health of a sprint it does not know as the sprint shown, and goes back to the active sprint', async () => {
    const w = await boardWorld();
    listed(w, [scrum(w)]);
    w.t.client.on(SPRINTS(w), noSprints);
    const split = { total: 3, todo: 2, inProgress: 1, completed: 0 };
    changedView(w, (answer) => ({
      board: scrum(w),
      sprint: { sprint_id: S2 },
      summary: {
        ...(answer.summary as object),
        sprint: { sprint_id: S2, state: 'planned', unit: 'tasks', estimate: split, tasks: split, days: null },
      },
    }));
    await opened(w, `?sprint=${S2}`);
    expect(screen.getByTestId('board.sprint.health.name')).toHaveTextContent('The sprint shown');
    expect(asked(w)[0]).toMatchObject({ sprint: S2 });
    fireEvent.change(await screen.findByTestId('board.sprint.choice'), { target: { value: '' } });
    await waitFor(() => expect(screen.getByTestId('board.address').textContent).not.toContain('sprint='));
    await waitFor(() => expect(asked(w).at(-1)).not.toHaveProperty('sprint'));
  });

  it('is asked for by both lists as the board asks for it', async () => {
    const w = await boardWorld();
    w.swimlane = 'urgency';
    listed(w, [scrum(w)]);
    const CARDS = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/columns/${TODO}/cards`;
    const LANES = `GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`;
    w.t.client.on(CARDS, () => ({ tasks: [w.rows[A]], readers: [], next_cursor: null, total: 1 }));
    w.t.client.on(LANES, () => ({ lanes: [{ key: 'later', count: 1 }], next_cursor: null, total: 1 }));
    mountBoard(w.t, `/columns/${TODO}?sprint=${S2}`);
    await waitFor(() => expect(screen.getAllByTestId('board.page.item')).toHaveLength(1));
    expect(w.t.client.of(CARDS)[0]!.target).toContain(`sprint=${S2}`);
    // the sprint narrows the list as a filter does: the page counts nothing of its own, for a screen reader neither
    const size = (item: string) => screen.getByTestId(item).closest('[aria-setsize]')!.getAttribute('aria-setsize');
    expect(screen.queryByTestId('board.page.count')).toBeNull();
    expect(size('board.page.item')).toBe('-1');
    cleanup();
    mountBoard(w.t, `/lanes?sprint=${S2}`);
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.item')).toHaveLength(1));
    expect(w.t.client.of(LANES)[0]!.target).toContain(`sprint=${S2}`);
    expect(screen.queryByTestId('board.lanes.page.count')).toBeNull();
    expect(size('board.lanes.item')).toBe('-1');
    // the number of a lane is the hub's and stays
    expect(screen.getByTestId('board.lanes.count')).toHaveTextContent(/^1 card$/);
    // an urgency this client does not know yet is named by its code
    expect(screen.getByTestId('board.lanes.link')).toHaveTextContent('later');
    cleanup();
    // what is no sprint's ID is never sent, and narrows nothing
    mountBoard(w.t, `/lanes?sprint=next`);
    await waitFor(() => expect(w.t.client.of(LANES).length).toBeGreaterThan(1));
    expect(w.t.client.of(LANES).at(-1)!.target).not.toContain('sprint=');
    expect(await screen.findByTestId('board.lanes.page.count')).toHaveTextContent(/^1 entry$/);
    expect(size('board.lanes.item')).toBe('1');
  });
});

describe('the names and the quick filters while they are read', () => {
  it('names an epic without a readable title by its key, and one without a key as such', async () => {
    const w = await boardWorld();
    w.swimlane = 'epic';
    const id = (at: number) => `0190f000-0000-7000-8000-00000000e1e${at}`;
    const epic = (at: number, fields: Record<string, unknown>) =>
      taskRow(w.t, { task_id: id(at), topic_id: TOPIC, issue_type: 'epic', ...fields }) as TaskRow;
    const key = { number: 50, key: { topic_id: TOPIC, number: 50 } };
    putTasks(w.t.store, [
      epic(1, { ...key, title_event_id: 'e901' }),
      epic(2, { title_event_id: 'e901' }),
      epic(3, {}),
      epic(4, key),
    ]);
    titled(w.t, id(3), 'Audit');
    putSealed(w.t.store, w.t.wg, [
      { ...sealed(w.t.wg, 901, 'task.meta', 'unused', null, 'unverifiable'), code: 'signature' },
    ]);
    w.t.client.on(`GET /v1/orgs/${w.t.org}/boards/${BOARD}/lanes`, () => ({
      lanes: [1, 2, 3, 4].map((at) => ({ key: id(at), count: 1 })),
      next_cursor: null,
      total: 4,
    }));
    mountBoard(w.t, '/lanes');
    await waitFor(() => expect(screen.getAllByTestId('board.lanes.link')).toHaveLength(4));
    expect(screen.getAllByTestId('board.lanes.link').map((item) => item.textContent)).toEqual([
      'Epic SEC-50',
      'An epic without a readable title',
      'Audit',
      'Loading the epic …',
    ]);
  });

  it('names a stored board without a readable name as such in the choice', async () => {
    const w = await boardWorld();
    listed(w, [boardBody(w), { ...boardBody(w), board_id: '0190f000-0000-7000-8000-00000000b003' }]);
    await opened(w);
    // two boards of one name are told apart by their number
    const names = within(screen.getByTestId('board.choice'))
      .getAllByRole('option')
      .map((option) => option.textContent);
    expect(names.filter((name) => name!.startsWith('Unnamed board'))).toEqual([
      'Unnamed board – no. 1',
      'Unnamed board – no. 2',
    ]);
  });

  it('reads no part of the board before its quick filters are known, and nothing after the page was left', async () => {
    const w = await boardWorld();
    const answer = held<unknown>();
    w.t.client.on(`GET /v1/scopes/${w.t.org}/events`, () => answer.promise);
    const router = mountBoard(w.t, `?qf=${F1}`);
    expect(await screen.findByTestId('board.filters.pending')).toHaveTextContent('The quick filters are being checked');
    expect(asked(w)).toHaveLength(0);
    router.dispose();
    cleanup();
    await act(async () => answer.resolve({ events: [], next_before: null, head: 0 }));
    expect(asked(w)).toHaveLength(0);
  });

  it('waits for the key a quick filter names, says a filter that is no query, and drops the last one switched off', async () => {
    const w = await boardWorld();
    putSealed(w.t.store, w.t.org, [
      sealed(w.t.org, 200, BOARD_KIND, BOARD, {
        name: 'Delivery',
        quick_filters: [
          { id: F1, name: 'Below the epic', query: 'parent = SEC-21', pinned: true },
          { id: F2, name: 'Broken', query: 'status = (', pinned: true },
        ],
      }),
    ]);
    const key = held<unknown>();
    w.t.client.on(`GET /v1/orgs/${w.t.org}/topics/${TOPIC}/keys/21`, () => key.promise);
    await opened(w);
    const filter = (id: string) => screen.getAllByTestId('board.filter').find((item) => item.dataset.filter === id)!;
    fireEvent.click(filter(F1));
    expect(await screen.findByTestId('board.filters.pending')).toBeInTheDocument();
    await act(async () => key.resolve({ task_id: C, current: true }));
    await waitFor(() => expect(screen.queryByTestId('board.filters.pending')).toBeNull());
    await waitFor(() => expect(asked(w).at(-1)!.query).toContain(C));
    fireEvent.click(filter(F1));
    await waitFor(() => expect(screen.getByTestId('board.address').textContent).not.toContain('qf='));
    fireEvent.click(filter(F2));
    const refused = await screen.findByTestId('board.filters.refused');
    expect(refused).toHaveAttribute('data-reason', 'problem');
    expect(refused).toHaveTextContent(/^The quick filters are not applied: .+/);
  });

  it('adds a page only to the pages of the same board and query', () => {
    const was = { of: 'a', ids: ['1'] };
    const add = onlyOf<{ of: string; ids: string[] }>('a', (now) => ({ ...now, ids: [...now.ids, '2'] }));
    expect(add(was)).toEqual({ of: 'a', ids: ['1', '2'] });
    const other = { of: 'b', ids: ['1'] };
    expect(add(other)).toBe(other);
  });
});
