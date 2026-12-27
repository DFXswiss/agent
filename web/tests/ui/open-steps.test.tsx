// The open steps of the person (ADR-2911, `ui/screens/home/OpenSteps.tsx`): the first ten on the start page with the
// way to all of them, nothing while none waits; the full list on the sub-page of the situations (`?show=steps`) with
// the hub's next page at its end, the empty sentence, a failed read with "Reload" and the kept rows of the last good
// one; a new notification and a changed number of the hub read the steps again.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { type AttentionAcross, putAcross } from '../../src/core/store/slices/attention';
import { putPage } from '../../src/core/store/slices/notifications';
import { I18nProvider } from '../../src/ui/i18n';
import { HomeSituationScreen } from '../../src/ui/screens/home/HomeScreen';
import { OpenStepList } from '../../src/ui/screens/home/OpenSteps';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { at, record } from '../core/attention/rows';
import { notification } from '../core/notifications/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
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
      { path: '/o/:org', element: <OpenStepList org={t.org} /> },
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

describe('the open steps on the start page', () => {
  it('reads and shows the first ten in the order of the hub, each with the way to its task, and the way to all', async () => {
    const t = await world((w) => ({ items: steps(w, 10), next_before: 'c', total: 12 }));
    home(t);
    await waitFor(() => expect(screen.getAllByTestId('home.steps.list.item')).toHaveLength(10));
    expect(t.client.of(ROUTE).map((call) => call.target)).toEqual(['/v1/me/open-steps?limit=10']);
    const links = screen.getAllByTestId('home.steps.open');
    expect(links.map((link) => link.dataset.task)).toEqual(steps(t, 10).map((one) => one.task.task_id));
    expect(links[0]).toHaveAttribute('href', `/o/${t.org}/t/${id(1)}`);
    expect(links[0]).toHaveTextContent('Step without a readable title');
    expect(screen.getAllByTestId('home.steps.since')).toHaveLength(10);
    const all = screen.getByTestId('home.steps.show-all');
    expect(all).toHaveAttribute('href', `/o/${t.org}/situation?show=steps`);
    // the hub's number of all steps, not that of the read ones
    expect(all).toHaveTextContent('Show all 12');
  });

  it('has no way to all while it shows every step', async () => {
    const t = await world((w) => ({ items: steps(w, 10), next_before: null }));
    home(t);
    await waitFor(() => expect(screen.getAllByTestId('home.steps.list.item')).toHaveLength(10));
    expect(screen.queryByTestId('home.steps.show-all')).toBeNull();
  });

  it('shows the urgency and a step of another organization with the way into that one', async () => {
    const t = await world((w) => ({
      items: [step(w, 1, { org_id: OTHER, urgency: 'urgent' })],
      next_before: null,
    }));
    home(t);
    expect(await screen.findByTestId('home.steps.open')).toHaveAttribute('href', `/o/${OTHER}/t/${id(1)}`);
    expect(screen.getByTestId('home.steps.urgency')).toHaveAttribute('data-urgency', 'urgent');
    expect(screen.getByTestId('home.steps.org')).not.toBeEmptyDOMElement();
  });

  it('shows nothing while none waits and when the first read failed', async () => {
    const t = await world(() => ({ items: [], next_before: null }));
    const { container } = home(t);
    await waitFor(() => expect(t.client.of(ROUTE)).toHaveLength(1));
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    cleanup();
    const failed = await world(() => Promise.reject(new Error('offline')));
    const second = home(failed);
    await waitFor(() => expect(failed.client.of(ROUTE)).toHaveLength(1));
    expect(second.container).toBeEmptyDOMElement();
  });

  it('reads the steps again on a new notice and on a changed number of the hub', async () => {
    let count = 1;
    const t = await world((w) => ({ items: steps(w, count), next_before: null }));
    home(t);
    await waitFor(() => expect(screen.getAllByTestId('home.steps.open')).toHaveLength(1));
    count = 2;
    // another kind of notice changes nothing; one of a task that waits for the person does
    act(() => putPage(t.store, [notification('n1')], null));
    expect(t.client.of(ROUTE)).toHaveLength(1);
    act(() => putPage(t.store, [notification('n2', { kind: 'task.attention' })], null));
    await waitFor(() => expect(screen.getAllByTestId('home.steps.open')).toHaveLength(2));
    count = 0;
    act(() => putAcross(t.store, { total: { open_person: 0 }, orgs: [] } as unknown as AttentionAcross));
    await waitFor(() => expect(screen.queryByTestId('home.steps.card')).toBeNull());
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
      'limit=50',
      'limit=50&before=c',
      'limit=50',
      'limit=50&before=c',
    ]);
  });

  it('says so while none waits', async () => {
    const t = await world(() => ({ items: [], next_before: null }));
    full(t);
    expect(await screen.findByTestId('home.steps.empty')).toHaveTextContent('No open step waits for you.');
  });

  it('says that a read failed, never that none waits, and reads again on "Reload"', async () => {
    let fail = true;
    const t = await world((w) =>
      fail ? Promise.reject(new Error('offline')) : { items: steps(w, 1), next_before: null },
    );
    full(t);
    expect(screen.getByTestId('home.steps.loading')).toBeVisible();
    expect(await screen.findByTestId('home.steps.failed')).toHaveTextContent(/^The open steps could not be read: \S/);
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
