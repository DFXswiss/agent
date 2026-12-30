// U-WEB-ui-tasks (volume, ADR-086 section 1): the task lists render a window of at most `LIST_MAX_ROWS` rows with
// that moves as the reader scrolls and reads a page only at the loaded end; the rows read titles and owners through one selector per list and
// are memoized on their content; the title search loads at most `SCAN_PAGES` further pages in its first step, goes on
// while the reader scrolls and says how many tasks it searched.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { PAGE_SIZE } from '../../src/core/tasks/list';
import { loadOverview } from '../../src/core/tasks/overview';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { sameTitle, selectRowInfo } from '../../src/ui/screens/tasks/hooks';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { SCAN_PAGES, SCAN_PAUSE_MS, scanPages } from '../../src/ui/screens/tasks/scan';
import { sameTaskItem, type TaskItemData } from '../../src/ui/screens/tasks/TaskItem';
import { TaskListAllScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { LIST_MAX_ROWS, ScanStatus } from '../../src/ui/screens/tasks/TaskTable';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { record as attention } from '../core/attention/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readOn } from './reach';

function mount(t: TaskWorld, path: string, element: ReactNode, route: string) {
  const router = createMemoryRouter([{ path: route, element }], { initialEntries: [path] });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const time = (n: number) => new Date(Date.UTC(2026, 10, 21, 12) - n * 60_000).toISOString();
const id = (n: number) => `task-${String(n).padStart(4, '0')}`;
const rowsOf = (t: TaskWorld, from: number, count: number) =>
  Array.from({ length: count }, (_, i) => taskRow(t, { task_id: id(from + i), last_activity_at: time(from + i) }));

function meta(t: TaskWorld, seq: number, task: string, title: string): EventEntry {
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `meta-${seq}`, kind: 'task.meta', task, author: t.me.id, ts: '2026-11-21T12:00:00.000Z' },
    body: { title },
  };
}

const before = (target: string) => new URLSearchParams(target.split('?')[1]).get('before');
const shown = () => screen.queryAllByTestId('tasks.row');
const titles = () => screen.queryAllByTestId('tasks.row.title').map((node) => node.textContent);
const pages = (t: TaskWorld) =>
  t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).filter((call) => before(call.target) !== null).length;

describe('task list window', () => {
  it('renders at most LIST_MAX_ROWS of 500 loaded tasks and reads a page only at the loaded end', async () => {
    // a task row is heavy: the window of the list is two pages, below the table's 200 (KOR-35)
    expect(LIST_MAX_ROWS).toBe(100);
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) =>
      before(target) === null
        ? { tasks: rowsOf(t, 0, 500), next_before: 'next' }
        : { tasks: rowsOf(t, 500, 50), next_before: null },
    );
    // the full list of the workgroup: its landing page shows only the first rows
    mount(t, `/o/${t.org}/w/${t.wg}/all`, <TaskListAllScreen />, '/o/:org/w/:wg/all');
    await waitFor(() => expect(shown()).toHaveLength(100));
    expect(screen.getByTestId('tasks.list')).toHaveAttribute('data-total', '500');
    expect(shown()[0]).toHaveAttribute('data-task', id(0));
    for (let move = 0; move < 8; move += 1) {
      readOn('tasks.list');
      expect(shown().length).toBeLessThanOrEqual(LIST_MAX_ROWS);
      // the range alone, never the number of the loaded rows (E-101)
      if (move === 0) expect(screen.getByTestId('tasks.list.status').textContent).toMatch(/^Showing entries \d+–\d+$/);
    }
    expect(shown().at(-1)).toHaveAttribute('data-task', id(499));
    expect(shown()).toHaveLength(LIST_MAX_ROWS);
    expect(screen.getByTestId('tasks.list.newer')).toBeInTheDocument();
    expect(pages(t)).toBe(0);
    readOn('tasks.list');
    await waitFor(() => expect(shown().at(-1)).toHaveAttribute('data-task', id(549)));
    expect(shown()).toHaveLength(LIST_MAX_ROWS);
    expect(pages(t)).toBe(1);
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = vi.fn();
    try {
      fireEvent.click(screen.getByTestId('tasks.list.newest'));
      expect(shown()[0]).toHaveAttribute('data-task', id(0));
      expect(shown()).toHaveLength(100);
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it('keeps every loaded board row reachable through the shared bounded window', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: rowsOf(t, 0, LIST_MAX_ROWS + 25).map((row) => ({
        ...row,
        attention: attention(row.task_id, { overview: 'working', situation: 'working', work_state: 'working' }),
      })),
      next_before: null,
    }));
    mount(t, `/o/${t.org}/tasks/all`, <OverviewScreen />, '/o/:org/tasks/all');
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(100));
    expect(screen.getAllByTestId('tasks.board.card')[0]!.closest('[aria-setsize]')).toHaveAttribute(
      'aria-setsize',
      '-1',
    );
    while (screen.queryByTestId('tasks.board.window.older') !== null) {
      expect(screen.getAllByTestId('tasks.board.card').length).toBeLessThanOrEqual(LIST_MAX_ROWS);
      readOn('tasks.board.window');
    }
    expect(screen.getByTestId('tasks.board.window')).toHaveAttribute('data-shown', String(LIST_MAX_ROWS));
    expect(
      screen.getByTestId('tasks.board').querySelector(`[data-task="${id(LIST_MAX_ROWS + 24)}"]`),
    ).toBeInTheDocument();
    expect(screen.getByTestId('tasks.board.window.newer')).toBeInTheDocument();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = vi.fn();
    try {
      fireEvent.click(screen.getByTestId('tasks.board.window.newest'));
      expect(screen.getByTestId('tasks.board').querySelector(`[data-task="${id(0)}"]`)).toBeInTheDocument();
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });
});

describe('bounded title search', () => {
  it(`loads at most ${SCAN_PAGES} further pages by itself and goes on while the reader scrolls`, async () => {
    const t = await taskWorld();
    const total = SCAN_PAGES + 4;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const page = Number(before(target) ?? 0);
      return {
        tasks: rowsOf(t, page * PAGE_SIZE, PAGE_SIZE),
        next_before: page + 1 < total ? String(page + 1) : null,
      };
    });
    putEvents(
      t.store,
      t.wg,
      // the one match is on the last page but one
      Array.from({ length: total * PAGE_SIZE }, (_, n) =>
        meta(t, n + 1, id(n), n === (SCAN_PAGES + 2) * PAGE_SIZE ? 'Match' : `Other ${n}`),
      ),
    );
    mount(t, `/o/${t.org}/tasks/all`, <OverviewScreen />, '/o/:org/tasks/all');
    await waitFor(() => expect(titles()).toHaveLength(PAGE_SIZE));
    expect(titles()[0]).toBe('Other 0');
    expect(screen.getByTestId('tasks.list.older')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'match' } });
    expect(screen.getByTestId('tasks.list-loading')).toBeInTheDocument();
    expect(screen.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'true');
    const status = await screen.findByTestId('tasks.search.status');
    expect(pages(t)).toBe(SCAN_PAGES);
    expect(status).toHaveTextContent(`Searched the ${(SCAN_PAGES + 1) * PAGE_SIZE} most recent tasks.`);
    expect(screen.getByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    expect(screen.queryByTestId('tasks.list-loading')).toBeNull();
    // no control: the end of the list reads one page each time it is in view
    for (let page = SCAN_PAGES + 1; page < total; page += 1) {
      await waitFor(() => readOn('tasks.list'));
      await waitFor(() => expect(pages(t)).toBe(page));
      await waitFor(() => expect(screen.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'false'));
    }
    expect(titles()).toEqual(['Match']);
    expect(screen.getByTestId('tasks.search.status')).toHaveTextContent('Searched every task.');
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
  });

  it('stops at a page of matches, waits for a running load and drops a replaced request', async () => {
    const t = await taskWorld();
    let release: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) =>
      before(target) === null
        ? { tasks: rowsOf(t, 0, 60), next_before: 'next' }
        : new Promise((resolve) => (release = resolve)),
    );
    putEvents(
      t.store,
      t.wg,
      Array.from({ length: 61 }, (_, n) => meta(t, n + 1, id(n), `Match ${n}`)),
    );
    mount(t, `/o/${t.org}/tasks/all`, <OverviewScreen />, '/o/:org/tasks/all');
    await waitFor(() => expect(shown()).toHaveLength(60));
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'match' } });
    // 60 matches are more than a page: nothing is loaded until the reader comes to the end
    expect(await screen.findByTestId('tasks.search.status')).toHaveTextContent('Searched the 60 most recent tasks.');
    // above the rows: nothing stands below a list that brings rows by itself
    expect(screen.getByTestId('tasks.search.status').compareDocumentPosition(shown()[0]!)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    expect(pages(t)).toBe(0);
    readOn('tasks.list');
    await waitFor(() => expect(pages(t)).toBe(1));
    expect(screen.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'true');
    // a new search text replaces the request while its page is loading: the new one waits for that load
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'match 6' } });
    expect(titles()).toEqual(['Match 6']);
    await act(async () => release({ tasks: rowsOf(t, 60, 1), next_before: null }));
    await waitFor(() => expect(titles()).toEqual(['Match 6', 'Match 60']));
    expect(pages(t)).toBe(1);
    expect(screen.getByTestId('tasks.search.status')).toHaveTextContent('Searched every task.');
  });

  it('ends a request at a failed page and shows the error instead of the status', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (before(target) !== null) throw new HubError('unavailable', 503);
      return { tasks: rowsOf(t, 0, 1), next_before: 'next' };
    });
    mount(t, `/o/${t.org}/tasks/all`, <OverviewScreen />, '/o/:org/tasks/all');
    await waitFor(() => expect(shown()).toHaveLength(1));
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'no such title' } });
    expect(await screen.findByTestId('tasks.error')).toBeInTheDocument();
    expect(pages(t)).toBe(1);
    expect(screen.queryByTestId('tasks.search.status')).toBeNull();
  });

  it('goes on by itself with one page after each pause where the list has no end to scroll to', async () => {
    const t = await taskWorld();
    const further = SCAN_PAGES + 2;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const page = Number(before(target) ?? 0);
      return { tasks: rowsOf(t, page, 1), next_before: page < further ? String(page + 1) : null };
    });
    const query = { org: t.org, wgs: [t.wg], state: null, search: 'no such title' };
    await loadOverview(t.context, query.wgs, query.state);
    vi.useFakeTimers();
    try {
      const search = scanPages(t.context, query, PAGE_SIZE, () => false, undefined, true);
      await vi.advanceTimersByTimeAsync(0);
      expect(pages(t)).toBe(SCAN_PAGES);
      // nothing is read before the pause is over, then one page for each pause
      await vi.advanceTimersByTimeAsync(SCAN_PAUSE_MS - 1);
      expect(pages(t)).toBe(SCAN_PAGES);
      await vi.advanceTimersByTimeAsync(1);
      expect(pages(t)).toBe(SCAN_PAGES + 1);
      await vi.advanceTimersByTimeAsync(SCAN_PAUSE_MS);
      expect(pages(t)).toBe(further);
      // the last page is read: the search ends
      await vi.advanceTimersByTimeAsync(SCAN_PAUSE_MS);
      await search;
      expect(pages(t)).toBe(further);
    } finally {
      vi.useRealTimers();
    }
  });

  it('names the total when the hub says it, that every task was searched, and a failure with "Try again"', () => {
    const again = vi.fn();
    const scan = { scanned: 1200, total: 5000, hasMore: true, loading: false, failed: false, again };
    const status = (next: typeof scan) => (
      <I18nProvider value={createI18n('de')}>
        <ScanStatus scan={next} />
      </I18nProvider>
    );
    const { rerender } = render(status(scan));
    expect(screen.getByTestId('tasks.search.status')).toHaveTextContent('1.200 von 5.000 Tasks durchsucht.');
    expect(screen.queryByRole('button')).toBeNull();
    rerender(status({ ...scan, hasMore: false }));
    expect(screen.getByTestId('tasks.search.status')).toHaveTextContent('Alle Tasks durchsucht.');
    rerender(status({ ...scan, loading: true }));
    expect(screen.queryByTestId('tasks.search.status')).toBeNull();
    rerender(status({ ...scan, failed: true }));
    fireEvent.click(screen.getByTestId('tasks.search.status.retry'));
    expect(again).toHaveBeenCalledTimes(1);
  });
});

describe('rows', () => {
  it('reads titles and owners of a list with one selector that keeps its map while nothing changed', async () => {
    const t = await taskWorld();
    const rows = [taskRow(t, { task_id: 'a' }), taskRow(t, { task_id: 'b' })] as TaskRow[];
    const select = selectRowInfo(rows);
    const first = select(t.store.getState());
    expect(first.get('a')).toEqual({ title: { status: 'missing' }, owner: null });
    putEvents(t.store, t.org, [{ ...meta(t, 1, 'x', 'x'), scopeId: t.org }]);
    expect(select(t.store.getState())).toBe(first);
    putEvents(t.store, t.wg, [meta(t, 1, 'a', 'Alpha')]);
    const second = select(t.store.getState());
    expect(second).not.toBe(first);
    expect(second.get('a')).toEqual({ title: { status: 'verified', text: 'Alpha' }, owner: t.me.id });
    putEvents(t.store, t.wg, [meta(t, 2, 'z', 'Other task')]);
    expect(select(t.store.getState())).toBe(second);
  });

  it('compares titles and row items by content', () => {
    const verified = { status: 'verified', text: 'A' } as const;
    const unverifiable = { status: 'unverifiable', code: 'signature_invalid' } as const;
    const missing = { status: 'missing' } as const;
    expect(sameTitle(verified, { status: 'verified', text: 'A' })).toBe(true);
    expect(sameTitle(verified, { status: 'verified', text: 'B' })).toBe(false);
    expect(sameTitle(unverifiable, { status: 'unverifiable', code: 'signature_invalid' })).toBe(true);
    expect(sameTitle(unverifiable, { status: 'unverifiable', code: 'other' })).toBe(false);
    expect(sameTitle(missing, { status: 'missing' })).toBe(true);
    expect(sameTitle(missing, verified)).toBe(false);
    const row = { task_id: 'a' } as TaskRow;
    const item: TaskItemData = {
      org: 'o',
      row,
      title: verified,
      owner: 'Ada',
      workgroup: null,
      now: 1,
      attention: undefined,
    };
    expect(sameTaskItem(item, { ...item, title: { status: 'verified', text: 'A' } })).toBe(true);
    for (const change of [
      { row: { ...row } },
      { org: 'p' },
      { owner: null },
      { workgroup: 'Default' },
      { now: 2 },
      { attention: attention('a', { overview: 'working', situation: 'working' }) },
      { assignee: 'person' },
      { topic: 'topic' },
      { figures: 'tokens' as const },
      { overview: true },
      { title: missing },
    ]) {
      expect(sameTaskItem(item, { ...item, ...change })).toBe(false);
    }
  });
});
