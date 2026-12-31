// The open steps of the person (ADR-2911, `ui/screens/home/OpenSteps.tsx`): on the start page the tile with
// the hub's number of them and the way to all of them (ADR-3861); the full list on the sub-page of the situations
// (`?show=steps`) with the hub's next page at its end, the search, the order and the empty sentence; at both places a
// failed read with "Reload" and what the last good one said; a new notification and a changed number of the hub read the steps
// again.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { type AttentionAcross, putAcross } from '../../src/core/store/slices/attention';
import { putEvents } from '../../src/core/store/slices/events';
import { putPage } from '../../src/core/store/slices/notifications';
import { I18nProvider } from '../../src/ui/i18n';
import { HomeSituationScreen } from '../../src/ui/screens/home/HomeScreen';
import { StepTile } from '../../src/ui/screens/home/OpenSteps';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { at, record } from '../core/attention/rows';
import { notification } from '../core/notifications/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { verified } from './chat-world';
import { explained } from './explained';

afterEach(() => cleanup());

const ROUTE = 'GET /v1/me/open-steps';
const OTHER = '0190f000-0000-7000-8000-00000000000b';
const id = (index: number) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`;

const step = (t: TaskWorld, index: number, row: Record<string, unknown> = {}) => ({
  task: taskRow(t, { task_id: id(index), main_session_id: null, ...row }),
  attention: record(id(index), { reason: 'assigned', since: at(index % 60) }),
});
const steps = (t: TaskWorld, count: number) => Array.from({ length: count }, (_, index) => step(t, index + 1));

/** A world whose hub answers `answer` for the open steps; the number of all steps is that of its items unless named. */
async function world(answer: (t: TaskWorld, before: string | null) => unknown): Promise<TaskWorld> {
  const t = await taskWorld();
  t.client.on(ROUTE, async (_body, target) => {
    const given = await answer(t, new URLSearchParams(target.split('?')[1]).get('before'));
    return { total: (given as { items: unknown[] }).items.length, ...(given as object) };
  });
  return t;
}

function mount(t: TaskWorld, path: string) {
  const app = appStandIn({ store: t.store, tasks: t.context, userId: t.me.id });
  const router = createMemoryRouter(
    [
      { path: '/o/:org', element: <StepTile org={t.org} /> },
      { path: '/o/:org/situation', element: <HomeSituationScreen /> },
    ],
    { initialEntries: [path] },
  );
  return render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const home = (t: TaskWorld) => mount(t, `/o/${t.org}`);
const full = (t: TaskWorld) => mount(t, `/o/${t.org}/situation?show=steps`);

/** The tile of the start page. */
const tile = () => screen.getByTestId('home.steps');

describe('the open steps on the start page', () => {
  it("shows the hub's number of them and leads to their list, reading no more than one and showing none", async () => {
    const t = await world((w) => ({ items: steps(w, 1), next_before: 'c', total: 12 }));
    home(t);
    // before the first answer the number is unknown, not zero
    expect(tile()).toHaveTextContent(/^Tasks assigned to you –$/);
    expect(tile()).toHaveAttribute('data-count', '');
    // the hub's number of all steps, not that of the read ones
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '12'));
    expect(tile()).toHaveTextContent(/^Tasks assigned to you 12$/);
    expect(tile()).toHaveAttribute('href', `/o/${t.org}/situation?show=steps`);
    expect(t.client.of(ROUTE).map((call) => call.target)).toEqual(['/v1/me/open-steps?limit=1']);
    // no step itself, and nothing read for its title
    expect(screen.queryByTestId('home.steps.open')).toBeNull();
    expect(t.client.calls).toHaveLength(1);
  });

  it('keeps its place with 0 while none waits', async () => {
    const t = await world(() => ({ items: [], next_before: null }));
    home(t);
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '0'));
    expect(screen.queryByTestId('home.steps.failed')).toBeNull();
  });

  it('says that a read failed, keeps the number of the last good one, and reads again on "Reload"', async () => {
    let fail = true;
    const t = await world((w) =>
      fail ? Promise.reject(new Error('offline')) : { items: steps(w, 1), next_before: null },
    );
    home(t);
    // the first read failed: a person must not take it for "nothing waits"
    expect(await screen.findByTestId('home.steps.failed')).toHaveTextContent(
      /^The tasks assigned to you could not be read: \S/,
    );
    expect(tile()).toHaveAttribute('data-count', '');
    fail = false;
    fireEvent.click(screen.getByTestId('home.steps.reload'));
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '1'));
    expect(screen.queryByTestId('home.steps.failed')).toBeNull();
    fail = true;
    act(() => putPage(t.store, [notification('n1', { kind: 'task.attention' })], null));
    expect(await screen.findByTestId('home.steps.failed')).toBeVisible();
    expect(tile()).toHaveAttribute('data-count', '1');
  });

  it('reads the number again on a new notice and on a changed number of the hub', async () => {
    let count = 1;
    const t = await world((w) => ({ items: steps(w, Math.min(count, 1)), next_before: null, total: count }));
    home(t);
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '1'));
    count = 2;
    // another kind of notice changes nothing; one of a task that waits for the person does
    act(() => putPage(t.store, [notification('n1')], null));
    expect(t.client.of(ROUTE)).toHaveLength(1);
    act(() => putPage(t.store, [notification('n2', { kind: 'task.attention' })], null));
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '2'));
    count = 0;
    act(() => putAcross(t.store, { total: { open_person: 0 }, orgs: [] } as unknown as AttentionAcross));
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '0'));
  });

  it('ignores an answer that comes after the page is gone', async () => {
    const waiting: { resolve: (value: unknown) => void; reject: (reason: unknown) => void }[] = [];
    const t = await world(() => new Promise((resolve, reject) => waiting.push({ resolve, reject })));
    for (const settle of [0, 1]) {
      const { unmount, container } = home(t);
      await waitFor(() => expect(waiting).toHaveLength(settle + 1));
      unmount();
      if (settle === 0) waiting[0]!.resolve({ items: steps(t, 1), next_before: null });
      else waiting[1]!.reject(new Error('late'));
      await act(async () => undefined);
      expect(container).toBeEmptyDOMElement();
    }
  });
});

describe('every open step on the sub-page of the situations', () => {
  it('lists them all with their number and the way back to Home', async () => {
    const t = await world((w) => ({ items: steps(w, 12), next_before: null }));
    full(t);
    await waitFor(() => expect(screen.getAllByTestId('home.steps.open')).toHaveLength(12));
    expect(screen.getByTestId('home.steps.page.count')).toHaveAttribute('data-count', '12');
    expect(screen.getByTestId('home.steps.page.back')).toHaveAttribute('href', `/o/${t.org}`);
    // how the list works stands behind the (i) of its heading, also that completing the task approves nothing
    expect(explained('home.steps.info')).toMatch(/longest waiting first.*completing the task alone, approves nothing/);
    // in the order of the hub, each with the way to its task and since when it waits
    const links = screen.getAllByTestId('home.steps.open');
    expect(links.map((link) => link.dataset.task)).toEqual(steps(t, 12).map((one) => one.task.task_id));
    expect(links[0]).toHaveAttribute('href', `/o/${t.org}/t/${id(1)}`);
    expect(links[0]).toHaveTextContent('Task without a readable title');
    expect(screen.getAllByTestId('home.steps.since')).toHaveLength(12);
  });

  it('shows the urgency and a step of another organization with the way into that one', async () => {
    const t = await world((w) => ({
      items: [step(w, 1, { org_id: OTHER, urgency: 'urgent' })],
      next_before: null,
    }));
    full(t);
    expect(await screen.findByTestId('home.steps.open')).toHaveAttribute('href', `/o/${OTHER}/t/${id(1)}`);
    expect(screen.getByTestId('home.steps.urgency')).toHaveAttribute('data-urgency', 'urgent');
    expect(screen.getByTestId('home.steps.org')).not.toBeEmptyDOMElement();
  });

  it('brings the next page of the hub at the end of the list, without a control', async () => {
    let fail = true;
    const t = await world((w, before) => {
      if (before === null) return { items: [step(w, 1)], next_before: 'c', total: 2 };
      return fail ? Promise.reject(new Error('offline')) : { items: [step(w, 2)], next_before: null, total: 2 };
    });
    full(t);
    const end = await screen.findByTestId('home.steps.page.rows.older');
    expect(screen.queryByTestId('home.steps.page.rows.load-more')).toBeNull();
    // a failed read keeps the rows and is repeated on request, for the same page
    act(() => end.focus());
    const retry = await screen.findByTestId('home.steps.page.rows.retry');
    expect(screen.getAllByTestId('home.steps.open')).toHaveLength(1);
    fail = false;
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getAllByTestId('home.steps.open')).toHaveLength(2));
    expect(screen.queryByTestId('home.steps.page.rows.older')).toBeNull();
    expect(t.client.of(ROUTE).map((call) => call.target.split('?')[1])).toEqual([
      'limit=50',
      'limit=50&before=c',
      // after a failure the shown pages are read again
      'limit=50',
      'limit=50&before=c',
    ]);
  });

  it('reads only the next page while scrolling, and every shown page again on a new notice', async () => {
    const t = await world((w, before) => {
      const page = before === null ? 1 : Number(before);
      // two steps a page: the focus goes on to the first new one, and only at the last one it asks for the next page
      const items = [step(w, 2 * page - 1), step(w, 2 * page)];
      return { items, next_before: page < 3 ? String(page + 1) : null, total: 6 };
    });
    full(t);
    const reads = () => t.client.of(ROUTE).map((call) => new URLSearchParams(call.target.split('?')[1]).get('before'));
    for (const shown of [2, 4, 6]) {
      await waitFor(() => expect(screen.getAllByTestId('home.steps.open')).toHaveLength(shown));
      if (shown < 6) act(() => screen.getByTestId('home.steps.page.rows.older').focus());
    }
    expect(reads()).toEqual([null, '2', '3']);
    act(() => putPage(t.store, [notification('n1', { kind: 'task.attention' })], null));
    await waitFor(() => expect(reads()).toEqual([null, '2', '3', null, '2', '3']));
  });

  it('keeps the news of a reload that still runs when the next page is asked for', async () => {
    let held: Promise<void> | null = null;
    let release: () => void = () => undefined;
    let first = 1;
    const t = await world(async (w, before) => {
      const page = before === null ? first : 9;
      const next = before === null ? 'c' : null;
      if (held !== null) await held;
      return { items: [step(w, page)], next_before: next, total: 2 };
    });
    full(t);
    const end = await screen.findByTestId('home.steps.page.rows.older');
    held = new Promise((resolve) => (release = resolve));
    first = 2;
    act(() => putPage(t.store, [notification('n1', { kind: 'task.attention' })], null));
    await waitFor(() => expect(t.client.of(ROUTE)).toHaveLength(2));
    act(() => end.focus());
    await waitFor(() => expect(t.client.of(ROUTE)).toHaveLength(3));
    held = null;
    act(() => release());
    const shown = () => screen.getAllByTestId('home.steps.open').map((link) => link.dataset.task);
    await waitFor(() => expect(shown()).toEqual([id(2), id(9)]));
  });

  it('searches the titles of the loaded steps and orders them by title, unreadable ones last', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE, () => ({ items: steps(t, 3), next_before: null, total: 3 }));
    const titled = (seq: number, title: string) => {
      const entry = verified(t, 'task.meta', { title }, { seq });
      return { ...entry, header: { ...entry.header, task: id(seq) } } as typeof entry;
    };
    putEvents(t.store, t.wg, [titled(1, 'Sign in at the bank'), titled(2, 'Approve the release')]);
    full(t);
    await screen.findByText('Sign in at the bank');
    const shown = () => screen.getAllByTestId('home.steps.open').map((link) => link.dataset.task);
    expect(shown()).toEqual([id(1), id(2), id(3)]);
    fireEvent.change(screen.getByTestId('home.steps.page.sort'), { target: { value: 'title' } });
    await waitFor(() => expect(shown()).toEqual([id(2), id(1), id(3)]));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'bank' } });
    await waitFor(() => expect(shown()).toEqual([id(1)]));
  });

  it('orders by title once the last page is read: a late and a failed page keep the order of the hub', async () => {
    const waiting: { resolve: (value: unknown) => void; reject: (reason: unknown) => void }[] = [];
    const t = await world((w, before) =>
      before === null
        ? { items: [step(w, 2), step(w, 3)], next_before: 'c', total: 3 }
        : new Promise((resolve, reject) => waiting.push({ resolve, reject })),
    );
    const titled = (seq: number, title: string) => {
      const entry = verified(t, 'task.meta', { title }, { seq });
      return { ...entry, header: { ...entry.header, task: id(seq) } } as typeof entry;
    };
    putEvents(t.store, t.wg, [titled(1, 'Approve the release'), titled(2, 'Sign in'), titled(3, 'Check the mail')]);
    full(t);
    await screen.findByText('Sign in');
    const shown = () => screen.getAllByTestId('home.steps.open').map((link) => link.dataset.task);
    fireEvent.change(screen.getByTestId('home.steps.page.sort'), { target: { value: 'title' } });
    // the last page is late: the rows stand as the hub gave them, and the page says so
    await waitFor(() => expect(waiting).toHaveLength(1));
    expect(screen.getByTestId('home.steps.page.reading')).toHaveTextContent('once the whole list is loaded');
    expect(shown()).toEqual([id(2), id(3)]);
    // it fails: still no order over a part of the list, and nothing is asked for again by itself
    await act(async () => waiting[0]!.reject(new Error('offline')));
    const retry = await screen.findByTestId('home.steps.page.rows.retry');
    expect(shown()).toEqual([id(2), id(3)]);
    expect(waiting).toHaveLength(1);
    fireEvent.click(retry);
    await waitFor(() => expect(waiting).toHaveLength(2));
    await act(async () => waiting[1]!.resolve({ items: [step(t, 1)], next_before: null, total: 3 }));
    await waitFor(() => expect(shown()).toEqual([id(1), id(3), id(2)]));
    expect(screen.queryByTestId('home.steps.page.reading')).toBeNull();
  });

  it('says so while none waits', async () => {
    const t = await world(() => ({ items: [], next_before: null }));
    full(t);
    expect(await screen.findByTestId('home.steps.empty')).toHaveTextContent('No task waits for you.');
  });

  it('says that a read failed, never that none waits, and reads again on "Reload"', async () => {
    let fail = true;
    const t = await world((w) =>
      fail ? Promise.reject(new Error('offline')) : { items: steps(w, 1), next_before: null },
    );
    full(t);
    expect(screen.getByTestId('home.steps.loading')).toBeVisible();
    expect(await screen.findByTestId('home.steps.failed')).toHaveTextContent(
      /^The tasks assigned to you could not be read: \S/,
    );
    expect(screen.queryByTestId('home.steps.empty')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('home.steps.reload'));
    expect(await screen.findByTestId('home.steps.open')).toBeVisible();
    // a later failed read keeps the rows and says that it failed
    fail = true;
    act(() => putPage(t.store, [notification('n1', { kind: 'task.attention' })], null));
    expect(await screen.findByTestId('home.steps.failed')).toBeVisible();
    expect(screen.getByTestId('home.steps.open')).toBeVisible();
  });
});
