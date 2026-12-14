// U-WEB-ui-start-net-free (06-web.md section 4.0, ADR-1189): what moves while the hub has the switch `start_net_free`
// on, whose start page shows only the figure of net free and its course – and stays as before while it is off. The
// badge of the decisions waiting for the user stands on "Tasks" instead of Home (sidebar, icon rail and bottom bar,
// never on both); the sub-pages of the situation view lead back to the tasks, whose landing page links them (each
// situation, every person) and keeps "Process analysis" of the organization; its empty state leads to "New task" of
// the default workgroup, whose composer shows the suggestions. The tests set the switch themselves.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { TILES } from '../../src/core/attention/tiles';
import { createI18n } from '../../src/core/i18n';
import { putSummary } from '../../src/core/store/slices/attention';
import { putEvents, type EventEntry } from '../../src/core/store/slices/events';
import { setLog } from '../../src/core/store/slices/orgs';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { START_NET_FREE, startNetFreeOn } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { BottomNav } from '../../src/ui/responsive/BottomNav';
import { HomeSituationScreen } from '../../src/ui/screens/home/HomeScreen';
import { nav as homeNav } from '../../src/ui/screens/home/nav';
import { HomePeopleScreen } from '../../src/ui/screens/home/people/PeopleScreen';
import { nav as tasksNav } from '../../src/ui/screens/tasks/nav';
import { TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { TasksLandingScreen } from '../../src/ui/screens/tasks/TasksLandingScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { type TaskWorld, taskWorld } from '../core/tasks/world';

const SUMMARY = {
  needs_decision: 2,
  needs_decision_mine: 3,
  blocked: 0,
  working: 0,
  done_since: 0,
  open_working: 0,
  open_waiting: 0,
  open_no_agent: 0,
  closed_since: 0,
  open_answer: 0,
  open_person: 0,
  open_merge: 0,
  open_decision: 0,
  open_stuck: 0,
  open_paused: 0,
  open_result: 0,
  open_todo: 0,
  open_total: 0,
};

/** The hub's switch, as `GET /v1/config` publishes it: set by the test itself. */
function switchTo(t: TaskWorld, on: boolean): void {
  t.store.update('config', (config) => ({
    ...config,
    config: { ...config.config, features: { [START_NET_FREE]: on } } as never,
  }));
}

function wrap(t: TaskWorld, children: ReactNode, locale: 'en' | 'de' = 'en') {
  const app = { store: t.store, tasks: t.context } as never;
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

function mount(t: TaskWorld, path: string, locale: 'en' | 'de' = 'en') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/situation', element: <HomeSituationScreen /> },
      { path: '/o/:org/people', element: <HomePeopleScreen /> },
      { path: '/o/:org/tasks', element: <TasksLandingScreen /> },
      { path: '/o/:org/w/:wg', element: <TaskListScreen /> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [path] },
  );
  render(wrap(t, <RouterProvider router={router} />, locale));
  return router;
}

/** A world whose default workgroup is named and holds no task; the hub counts none. */
async function world(on: boolean, options: { member?: boolean; unnamed?: boolean } = {}): Promise<TaskWorld> {
  const t = await taskWorld({ member: options.member ?? false });
  switchTo(t, on);
  const event = (seq: number, header: Record<string, unknown>, body: unknown): EventEntry => ({
    org: t.org,
    scopeId: t.org,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${t.org}-${seq}`, ts: '2026-11-21T12:00:00.000Z', ...header },
    body,
  });
  if (!options.unnamed)
    putEvents(t.store, t.org, [event(1, { kind: 'wg.profile', wg: t.wg, author: t.me.id }, { name: 'Default' })]);
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
    by_status: { todo: 0, inProgress: 0, completed: 0 },
    by_urgency: { low: 0, normal: 0, high: 0, urgent: 0 },
    by_situation: {},
    total: 0,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => SUMMARY);
  for (const scope of [t.org, t.wg])
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return t;
}

describe('the switch', () => {
  it('is on only where the hub says true', async () => {
    const t = await taskWorld();
    expect(startNetFreeOn(t.store.getState())).toBe(false);
    switchTo(t, true);
    expect(startNetFreeOn(t.store.getState())).toBe(true);
    switchTo(t, false);
    expect(startNetFreeOn(t.store.getState())).toBe(false);
  });
});

describe('the badge of the decisions waiting for the user', () => {
  it('stands on Home while the switch is off and on "Tasks" while it is on, in the sidebar and the bottom bar', async () => {
    const t = await world(false);
    setActiveOrg(t.store, t.org);
    render(
      wrap(
        t,
        <MemoryRouter>
          <Nav entries={[...homeNav, ...tasksNav]} />
          <BottomNav entries={[...homeNav, ...tasksNav]} />
        </MemoryRouter>,
      ),
    );
    act(() => putSummary(t.store, t.org, SUMMARY));
    const badgeIn = (id: string) => within(screen.getByTestId(id)).queryByTestId('shell.badge.attention');
    await waitFor(() => expect(badgeIn('shell.nav.home')).toHaveAttribute('data-count', '3'));
    expect(badgeIn('shell.bottom.home')).toHaveTextContent('33 waiting for your decision');
    expect(badgeIn('shell.nav.work')).toBeNull();
    expect(badgeIn('shell.bottom.tasks')).toBeNull();
    act(() => switchTo(t, true));
    expect(badgeIn('shell.nav.home')).toBeNull();
    expect(badgeIn('shell.bottom.home')).toBeNull();
    expect(badgeIn('shell.nav.work')).toHaveAttribute('data-count', '3');
    expect(badgeIn('shell.bottom.tasks')).toHaveTextContent('33 waiting for your decision');
    expect(screen.getAllByTestId('shell.badge.attention')).toHaveLength(2);
    // the description of the link names it, as on Home
    expect(screen.getByTestId('shell.nav.work')).toHaveAccessibleDescription('3 waiting for your decision');
  });
});

describe('the sub-pages of the situation view', () => {
  it('lead back to the start page while the switch is off', async () => {
    const t = await world(false);
    mount(t, `/o/${t.org}/situation?show=decision`);
    const back = await screen.findByTestId('home.situation.back');
    expect(back).toHaveAttribute('href', `/o/${t.org}?show=decision`);
    expect(back).toHaveTextContent('Home');
    cleanup();
    mount(t, `/o/${t.org}/people`);
    const people = await screen.findByTestId('home.people.back');
    expect(people).toHaveAttribute('href', `/o/${t.org}?by=person`);
    expect(people).toHaveTextContent('Home');
  });

  it('lead back to the tasks while the switch is on, which link them', async () => {
    const t = await world(true);
    const router = mount(t, `/o/${t.org}/situation?show=done`);
    const back = await screen.findByTestId('home.situation.back');
    expect(back).toHaveAttribute('href', `/o/${t.org}/tasks`);
    expect(back).toHaveTextContent('All tasks');
    fireEvent.click(back);
    // the tasks link every situation and every person, the situations behind one closed control
    const views = await screen.findByTestId('tasks.start-views');
    const situations = within(views).getByTestId('tasks.situations');
    expect(situations).toHaveAttribute('data-open', 'false');
    fireEvent.click(within(situations).getByTestId('tasks.situations.toggle'));
    const links = within(situations).getAllByTestId('tasks.situation.link');
    expect(links.map((link) => link.getAttribute('href'))).toEqual(
      TILES.map((tile) => `/o/${t.org}/situation?show=${tile}`),
    );
    expect(links.map((link) => link.textContent)).toContain('Finished today');
    fireEvent.click(within(views).getByTestId('tasks.people'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/people`);
    const people = await screen.findByTestId('home.people.back');
    expect(people).toHaveAttribute('href', `/o/${t.org}/tasks`);
  });
});

describe('the landing page of the tasks', () => {
  it('keeps "Process analysis" of the organization and leads to "New task" of the default workgroup, in German', async () => {
    const t = await world(true);
    const router = mount(t, `/o/${t.org}/tasks`, 'de');
    const views = await screen.findByTestId('tasks.start-views');
    expect(within(views).getByTestId('tasks.situations.toggle')).toHaveTextContent('Nach Lage');
    expect(within(views).getByTestId('tasks.people')).toHaveTextContent('Nach Person');
    const analysis = within(views).getByTestId('tasks.org-analysis');
    expect(analysis).toHaveAttribute('data-open', 'false');
    fireEvent.click(within(analysis).getByTestId('tasks.org-analysis.toggle'));
    expect(within(analysis).getByTestId('analysis.open')).toHaveAttribute('data-scope', 'org');
    // no task yet: how to create one, and the way to the composer of the default workgroup
    const empty = await screen.findByTestId('tasks.empty');
    expect(empty).toHaveTextContent('Öffne „Neuer Task“ auf der Seite einer Workgroup');
    const create = screen.getByTestId('tasks.overview.create');
    expect(create).toHaveTextContent('Task in Default anlegen');
    fireEvent.click(create);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}`));
    expect(router.state.location.search).toBe('?new=1');
    // the composer stands open with the suggestions of the start page
    expect(await screen.findByTestId('composer.chips')).toBeVisible();
  });

  it('names a workgroup without a name by the word of the catalog', async () => {
    const t = await world(true, { unnamed: true });
    mount(t, `/o/${t.org}/tasks`);
    expect(await screen.findByTestId('tasks.overview.create')).toHaveTextContent(/^Create a task in Workgroup$/);
  });

  it('offers no analysis to a person who writes no workgroup', async () => {
    const t = await world(true, { member: true });
    await t.world.batch(t.ada, [{ type: 'remove', subject: t.me.id }]);
    setLog(t.store, t.org, t.world.log!);
    mount(t, `/o/${t.org}/tasks`);
    const views = await screen.findByTestId('tasks.start-views');
    expect(within(views).queryByTestId('tasks.org-analysis')).toBeNull();
    expect(within(views).getByTestId('tasks.people')).toBeInTheDocument();
  });

  it('is the page of before while the switch is off', async () => {
    const t = await world(false);
    const router = mount(t, `/o/${t.org}/tasks`);
    const empty = await screen.findByTestId('tasks.empty');
    expect(screen.queryByTestId('tasks.start-views')).toBeNull();
    expect(empty).toHaveTextContent('To create a task, open Home');
    expect(screen.getByTestId('tasks.overview.create')).toHaveTextContent(/^Create a task on Home$/);
    fireEvent.click(screen.getByTestId('tasks.overview.create'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}`));
  });

  it('keeps the composer of a workgroup without the suggestions while the switch is off', async () => {
    const t = await world(false);
    mount(t, `/o/${t.org}/w/${t.wg}?new=1`);
    expect(await screen.findByTestId('composer.prompt')).toBeVisible();
    expect(screen.queryByTestId('composer.chips')).toBeNull();
  });
});
