// U-WEB-ui-start-net-free (06-web.md section 4.0, ADR-1189): what moves while the hub has the switch `start_net_free`
// on, and stays as before while it is off. The badge of the decisions waiting for the user stands on "Tasks" instead of
// Home (sidebar, icon rail and bottom bar, never on both); the situations have their one page, the sub-page
// `/o/:org/situation` with their tiles, linked once from the start page ("Situations") and leading back to it; the
// landing page of the tasks links every person and keeps "Process analysis" of the organization, but no situation; its
// empty state leads to "New task" of the default workgroup, whose composer shows the suggestions. The tests set the
// switch themselves.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { TILES } from '../../src/core/attention/tiles';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { failAcross, putAcross, putSummary } from '../../src/core/store/slices/attention';
import { putEvents, type EventEntry } from '../../src/core/store/slices/events';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { setProfile } from '../../src/core/store/slices/me';
import { setLog } from '../../src/core/store/slices/orgs';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { START_NET_FREE, startNetFreeOn } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { BottomNav } from '../../src/ui/responsive/BottomNav';
import { HomeSituationScreen } from '../../src/ui/screens/home/HomeScreen';
import { nav as homeNav } from '../../src/ui/screens/home/nav';
import { MORE_TILES, SUMMARY_TILES } from '../../src/ui/screens/home/Overview';
import { HomePeopleScreen } from '../../src/ui/screens/home/people/PeopleScreen';
import { StartScreen } from '../../src/ui/screens/home/routes';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { workgroupLabel } from '../../src/ui/screens/tasks/FirstTask';
import { nav as tasksNav } from '../../src/ui/screens/tasks/nav';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { actors } from '../core/log/world';
import { account, asked, SUMMARY as FIGURES, variant } from '../core/subscriptions/answer';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { explained, infoTexts } from './explained';
import { operatorOf } from './operator-world';

const LIST = 'GET /v1/me/subscriptions';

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
  open_pull: 0,
  open_result: 0,
  open_todo: 0,
  open_total: 0,
};

/** Another organization of the user. */
const OTHER = '0190f000-0000-7000-8000-0000000000e1';

/** The hub's switch, as `GET /v1/config` publishes it: set by the test itself. */
function switchTo(t: TaskWorld, on: boolean): void {
  t.store.update('config', (config) => ({
    ...config,
    config: { ...config.config, features: { [START_NET_FREE]: on } } as never,
  }));
}

function wrap(t: TaskWorld, children: ReactNode, locale: 'en' | 'de' = 'en') {
  const app = appStandIn({ store: t.store, tasks: t.context, userId: t.me.id });
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

function mount(t: TaskWorld, path: string, locale: 'en' | 'de' = 'en') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org', element: <StartScreen /> },
      { path: '/o/:org/situation', element: <HomeSituationScreen /> },
      { path: '/o/:org/people', element: <HomePeopleScreen /> },
      { path: '/o/:org/tasks', element: <OverviewScreen /> },
      { path: '/o/:org/tasks/all', element: <OverviewScreen /> },
      { path: '/o/:org/w/:wg', element: <TaskListScreen /> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [path] },
  );
  render(wrap(t, <RouterProvider router={router} />, locale));
  return router;
}

/** The start page of net free (a lazy screen) of an unlocked session, with its one link to the situations. */
async function start(t: TaskWorld, locale: 'en' | 'de' = 'en') {
  await preloadScreens();
  setPhase(t.store, 'unlocked');
  const router = mount(t, `/o/${t.org}`, locale);
  return { router, situations: await screen.findByTestId('home.situations') };
}

/** The number of `tile` on the sub-page of the situations: the switch of its list. */
const tileSwitch = (tile: string): HTMLElement => screen.getByTestId(`overview.count.${tile}`);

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
  t.client.on(`GET /v1/orgs/${t.org}/tasks`, () => ({ tasks: [], next_before: null, total: 0 }));
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  // the reader's waiting tasks (Home's card "Waiting for you" and the badge of Home) are 4; every other list is empty
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => {
    const waiting = target.includes('mine=') && target.includes('overview=waiting') ? 4 : 0;
    return {
      by_status: { todo: 0, inProgress: waiting, completed: 0 },
      by_urgency: { low: 0, normal: waiting, high: 0, urgent: 0 },
      by_situation: {
        answer: 0,
        person: 0,
        merge: 0,
        decision: 0,
        stuck: 0,
        paused: 0,
        pull: 0,
        result: 0,
        todo: 0,
        working: 0,
      },
      total: waiting,
    };
  });
  t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => SUMMARY);
  // the counters over every org of the user, as the start page's tiles read them: this org and one other, whose tasks
  // finished today (5) count in "Finished today"; two subscriptions need their owner
  t.client.on('GET /v1/me/attention/summary', () => ({
    total: { ...SUMMARY, open_answer: 1, open_decision: 4, closed_since: 7, open_total: 9 },
    orgs: [
      { org_id: t.org, summary: { ...SUMMARY, open_answer: 1, open_decision: 4, closed_since: 2, open_total: 9 } },
      { org_id: OTHER, summary: { ...SUMMARY, closed_since: 5 } },
    ],
    subscription_requests: 2,
    org_subscription_requests: 0,
  }));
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

describe('the red counts of Home and Tasks', () => {
  it('Home keeps the number of its card in both states; "Tasks" adds the decisions while the switch is on', async () => {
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
    // on Home: the number of its card "Waiting for you", read from the hub's counters
    await waitFor(() => expect(badgeIn('shell.nav.home.badges')).toHaveAttribute('data-count', '4'));
    expect(badgeIn('shell.bottom.home')).toHaveTextContent('44 waiting for you');
    expect(badgeIn('shell.nav.work.badges')).toBeNull();
    expect(badgeIn('shell.bottom.tasks')).toBeNull();
    act(() => switchTo(t, true));
    // Home shows its card "Waiting for you" with the switch on as well: its badge stays (the shots of the seeded hub,
    // whose switch is on, showed Home without it)
    expect(badgeIn('shell.nav.home.badges')).toHaveAttribute('data-count', '4');
    expect(badgeIn('shell.bottom.home')).toHaveTextContent('44 waiting for you');
    expect(badgeIn('shell.nav.work.badges')).toHaveAttribute('data-count', '3');
    expect(badgeIn('shell.bottom.tasks')).toHaveTextContent('33 waiting for your decision');
    expect(screen.getAllByTestId('shell.badge.attention')).toHaveLength(4);
    // the description of the link names it, as on Home
    expect(screen.getByTestId('shell.nav.work')).toHaveAccessibleDescription('3 waiting for your decision');
  });

  it('"Tasks" shows nothing before the first answer of the hub and reads its number again after a reconnect', async () => {
    const t = await world(true);
    let mine = 3;
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    const route = `GET /v1/orgs/${t.org}/attention/summary`;
    t.client.on(route, async () => {
      await held;
      return { ...SUMMARY, needs_decision_mine: mine };
    });
    setActiveOrg(t.store, t.org);
    render(
      wrap(
        t,
        <MemoryRouter>
          <Nav entries={tasksNav} />
        </MemoryRouter>,
      ),
    );
    await waitFor(() => expect(t.client.of(route)).toHaveLength(1));
    expect(screen.queryByTestId('shell.badge.attention')).toBeNull();
    await act(async () => release());
    await waitFor(() => expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '3'));
    // the frames sent while the channel was down are not replayed: the counters are read again
    mine = 5;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(screen.getByTestId('shell.badge.attention')).toHaveAttribute('data-count', '5'), {
      timeout: 4000,
    });
  });
});

describe('the sub-pages of the situation view', () => {
  it('lead back to the start page while the switch is off', async () => {
    const t = await world(false);
    mount(t, `/o/${t.org}/situation?show=decision`);
    const back = await screen.findByTestId('home.situation.back');
    expect(back).toHaveAttribute('href', `/o/${t.org}`);
    expect(back).toHaveTextContent('Home');
    cleanup();
    // every person: back to the situations, whose switch "By person" opens it
    mount(t, `/o/${t.org}/people`);
    const people = await screen.findByTestId('home.people.back');
    expect(people).toHaveAttribute('href', `/o/${t.org}/situation`);
    expect(people).toHaveTextContent('Situations');
  });

  it('lead back to the page that links them while the switch is on: the start page, the tasks for every person', async () => {
    const t = await world(true);
    const { router, situations } = await start(t);
    // "Situations" of the start page leads to their sub-page, whose way back leads to the start page
    expect(situations).toHaveAttribute('href', `/o/${t.org}/situation`);
    fireEvent.click(situations);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/situation`));
    fireEvent.click(await waitFor(() => tileSwitch('done')));
    expect(router.state.location.search).toBe('?show=done');
    // "By situation" is the view of this page already: a press on it leads nowhere
    fireEvent.click(screen.getByTestId('agents.switch.situation'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/situation`);
    expect(router.state.location.search).toBe('?show=done');
    const back = await screen.findByTestId('home.situation.back');
    expect(back).toHaveAttribute('href', `/o/${t.org}`);
    expect(back).toHaveTextContent(/^Home$/);
    fireEvent.click(back);
    expect(await screen.findByTestId('home.situations')).toBeInTheDocument();
    expect(router.state.location.search).toBe('');
    cleanup();
    // the tasks link every person and no situation: the situations stand on their sub-page, linked from the start page
    // (rule E-61)
    const tasks = mount(t, `/o/${t.org}/tasks`);
    const views = await screen.findByTestId('tasks.start-views');
    // above the tasks, whose list reads on while it is scrolled
    expect(views.compareDocumentPosition(screen.getByTestId('tasks.dashboard'))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(within(views).queryByTestId('tasks.situations')).toBeNull();
    expect(screen.queryAllByTestId('tasks.situation.link')).toHaveLength(0);
    expect(document.querySelector('a[href*="/situation"]')).toBeNull();
    expect(screen.queryByText('By situation')).toBeNull();
    fireEvent.click(within(views).getByTestId('tasks.people'));
    expect(tasks.state.location.pathname).toBe(`/o/${t.org}/people`);
    const people = await screen.findByTestId('home.people.back');
    expect(people).toHaveAttribute('href', `/o/${t.org}/tasks`);
    expect(people).toHaveTextContent(/^All tasks$/);
  });
});

describe('the numbers and the other organizations of the situations', () => {
  it('names each situation with the hub number of its tile on their sub-page, in German too', async () => {
    const t = await world(true);
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    const served = t.client.routes.get('GET /v1/me/attention/summary')!;
    t.client.on('GET /v1/me/attention/summary', async (body, target) => {
      await held;
      return served(body, target);
    });
    await preloadScreens();
    setPhase(t.store, 'unlocked');
    mount(t, `/o/${t.org}/situation`, 'de');
    // every situation stands open on its sub-page (the start page shows the five task states)
    expect(await screen.findByTestId('overview.more')).toHaveAttribute('data-open', 'true');
    // unknown counters: no number
    expect(tileSwitch('answer')).toHaveTextContent(/^–$/);
    await act(async () => release());
    await waitFor(() => expect(tileSwitch('answer')).toHaveTextContent(/^1$/));
    expect(tileSwitch('answer')).toHaveAccessibleName('Wartet auf Antwort: 1');
    // "Needs a decision" with the two subscriptions that need their owner, as its tile counts them
    expect(tileSwitch('decision')).toHaveAttribute('data-count', '6');
    // "Finished today" over every organization of the user
    expect(tileSwitch('done')).toHaveAttribute('data-count', '7');
    expect(tileSwitch('working')).toHaveAttribute('data-count', '0');
    // every situation once: the six that need a person, then the others
    const order = screen
      .queryAllByTestId(/^overview\.count\.(?!value$)[a-z_]+$/)
      .map((node) => node.dataset.testid!.slice('overview.count.'.length));
    expect(order).toEqual([...SUMMARY_TILES, ...MORE_TILES]);
    expect([...order].sort()).toEqual([...TILES].sort());
  });

  it('names the other organizations with tasks of the situation on its sub-page while the switch is on', async () => {
    const t = await world(true);
    mount(t, `/o/${t.org}/situation?show=done`);
    const elsewhere = await screen.findByTestId('overview.elsewhere');
    expect(within(elsewhere).getByTestId('overview.elsewhere.toggle')).toHaveTextContent('In other organizations (1)');
    fireEvent.click(within(elsewhere).getByTestId('overview.elsewhere.toggle'));
    const [other] = within(elsewhere).getAllByTestId('overview.elsewhere.org');
    expect(other).toHaveAttribute('href', `/o/${OTHER}/situation?show=done`);
    expect(other).toHaveAttribute('data-count', '5');
    expect(other).toHaveTextContent(/^5 in another organization: /);
  });

  it('names no other organization where none has tasks of the situation, and the others with the switch off too', async () => {
    const t = await world(true);
    mount(t, `/o/${t.org}/situation?show=answer`);
    await screen.findByTestId('home.situation.back');
    await waitFor(() => expect(t.client.of('GET /v1/me/attention/summary').length).toBeGreaterThan(0));
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    cleanup();
    // the situations have one page whatever the switch: the same overview with the other organizations
    const off = await world(false);
    mount(off, `/o/${off.org}/situation?show=done`);
    expect(await screen.findByTestId('overview.elsewhere')).toBeInTheDocument();
  });
});

describe('what each situation means', () => {
  it('stands behind the (i) of "More situations", one line per situation, in German too', async () => {
    const t = await world(true);
    mount(t, `/o/${t.org}/situation`);
    const panel = await screen.findByTestId('overview.more.panel');
    const items = within(panel).getAllByRole('listitem');
    // one per situation (`attention.overview.hint.<tile>` after its name), those that need a person first; the lines
    // themselves hold the number and the name alone
    const all = [...SUMMARY_TILES, ...MORE_TILES];
    const en = createI18n('en').t;
    expect(items).toHaveLength(all.length);
    expect(infoTexts('overview.more.info')).toEqual(
      all.map((tile) => `${en(`attention.overview.${tile}`)}: ${en(`attention.overview.hint.${tile}`)}`),
    );
    expect(items[all.indexOf('result')]).toContainElement(tileSwitch('result'));
    expect(panel).not.toHaveTextContent(en('attention.overview.hint.result'));
    cleanup();
    mount(t, `/o/${t.org}/situation`, 'de');
    await screen.findByTestId('overview.more.panel');
    expect(infoTexts('overview.more.info').at(-1)).toBe('Heute fertig: Seit Mitternacht – nicht bei den offenen');
  });

  it('stands behind the (i) beside the heading of the sub-page of a situation, in German too', async () => {
    const t = await world(true);
    mount(t, `/o/${t.org}/situation?show=decision`);
    const info = await screen.findByTestId('home.situation.info');
    expect(infoTexts('home.situation.info')).toEqual(['A connection, credit, a computer or model quota']);
    const title = screen.getByTestId('home.situation.title');
    expect(title.compareDocumentPosition(info) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    cleanup();
    mount(t, `/o/${t.org}/situation?show=done`, 'de');
    await screen.findByTestId('home.situation.info');
    expect(infoTexts('home.situation.info')).toEqual(['Seit Mitternacht – nicht bei den offenen']);
  });

  it('stands there while the switch is off as well: the situations have one page', async () => {
    const t = await world(false);
    mount(t, `/o/${t.org}/situation?show=decision`);
    await screen.findByTestId('home.situation.back');
    expect(infoTexts('home.situation.info')).toEqual(['A connection, credit, a computer or model quota']);
  });
});

describe('the landing page of the tasks', () => {
  it('keeps "Process analysis" of the organization and leads to "New task" of the default workgroup, in German', async () => {
    const t = await world(true);
    const router = mount(t, `/o/${t.org}/tasks`, 'de');
    const views = await screen.findByTestId('tasks.start-views');
    // "By person" and "Process analysis", no "By situation" (its numbers stand on the start page)
    expect(within(views).queryByTestId('tasks.situations')).toBeNull();
    expect(views).not.toHaveTextContent('Nach Lage');
    expect(within(views).getByTestId('tasks.people')).toHaveTextContent('Nach Person');
    const analysis = within(views).getByTestId('tasks.org-analysis');
    expect(analysis).toHaveAttribute('data-open', 'false');
    expect(within(views).queryByTestId('home.read-only')).toBeNull();
    fireEvent.click(within(analysis).getByTestId('tasks.org-analysis.toggle'));
    expect(within(analysis).getByTestId('analysis.open')).toHaveAttribute('data-scope', 'org');
    // its workgroups named as the start page's composer named them
    fireEvent.click(within(analysis).getByTestId('analysis.open'));
    expect(await screen.findByTestId('analysis.wg')).toHaveTextContent(/^Default$/);
    fireEvent.click(screen.getByTestId('analysis.cancel'));
    // no task yet: how to create one, and the way to the composer of the default workgroup
    const empty = await screen.findByTestId('tasks.empty');
    // one word for the workgroup in both texts of the empty state, as the button's fallback names it
    const how = explained('tasks.overview.info');
    expect(how).toContain('Öffne „Neuer Task“ auf der Seite einer Arbeitsgruppe');
    expect(how).not.toContain('Workgroup');
    expect(empty).not.toHaveTextContent('Workgroup');
    const create = screen.getByTestId('tasks.overview.create');
    expect(create).toHaveTextContent('Task in Default anlegen');
    fireEvent.click(create);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}`));
    expect(router.state.location.search).toBe('?new=1');
    // the composer stands open with the suggestions of the start page
    expect(await screen.findByTestId('composer.chips')).toBeVisible();
  });

  it('names a workgroup without a name as the start page did, the default one as such, in German too', async () => {
    const t = await world(true, { unnamed: true });
    mount(t, `/o/${t.org}/tasks`);
    expect(await screen.findByTestId('tasks.overview.create')).toHaveTextContent(
      /^Create a task in Default workgroup$/,
    );
    cleanup();
    mount(t, `/o/${t.org}/tasks`, 'de');
    expect(await screen.findByTestId('tasks.overview.create')).toHaveTextContent(
      /^Task in Standard-Arbeitsgruppe anlegen$/,
    );
    expect(explained('tasks.overview.info')).toContain('auf der Seite einer Arbeitsgruppe');
    // any other workgroup without a name: the word of the start page's composer
    const state = t.store.getState().orgs.byId[t.org]!.log!.state;
    expect(workgroupLabel(createI18n('de').t, EMPTY_DIRECTORY, state, 'another')).toBe('Arbeitsgruppe');
    expect(workgroupLabel(createI18n('en').t, EMPTY_DIRECTORY, state, 'another')).toBe('Workgroup');
    expect(workgroupLabel(createI18n('en').t, EMPTY_DIRECTORY, state, t.wg)).toBe('Default workgroup');
  });

  it('offers no analysis to a person who writes no workgroup', async () => {
    const t = await world(true, { member: true });
    await t.world.batch(t.ada, [{ type: 'remove', subject: t.me.id }]);
    setLog(t.store, t.org, t.world.log!);
    mount(t, `/o/${t.org}/tasks`);
    const views = await screen.findByTestId('tasks.start-views');
    expect(within(views).queryByTestId('tasks.org-analysis')).toBeNull();
    expect(within(views).getByTestId('tasks.people')).toBeInTheDocument();
    // the start page's note instead of "New task", once; the empty state offers no way to "New task"
    expect(within(views).getByTestId('home.read-only')).toHaveTextContent(
      "You can read this organization's tasks but not create any here.",
    );
    expect(screen.getAllByTestId('home.read-only')).toHaveLength(1);
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent(/^There are no tasks yet\.$/);
    expect(screen.queryByTestId('tasks.overview.create')).toBeNull();
    // and "New task" of the start page's address leads nowhere for them: the start page stays
    cleanup();
    await preloadScreens();
    setPhase(t.store, 'unlocked');
    const router = mount(t, `/o/${t.org}?new=1`);
    expect(await screen.findByTestId('home.netfree')).toBeInTheDocument();
    expect(`${router.state.location.pathname}${router.state.location.search}`).toBe(`/o/${t.org}?new=1`);
  });

  it('is the page of before while the switch is off', async () => {
    const t = await world(false);
    const router = mount(t, `/o/${t.org}/tasks`);
    const empty = await screen.findByTestId('tasks.empty');
    expect(screen.queryByTestId('tasks.start-views')).toBeNull();
    expect(empty).toHaveTextContent(/^There are no tasks yet\.Create a task on Home$/);
    expect(explained('tasks.overview.info')).toContain('To create a task, open Home');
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

describe('the full list of the tasks without a task', () => {
  it('leads to "New task" of the default workgroup while the switch is on, as the landing page, in German too', async () => {
    const t = await world(true);
    const router = mount(t, `/o/${t.org}/tasks/all`);
    const empty = await screen.findByTestId('tasks.empty');
    expect(empty).toHaveTextContent(/^There are no tasks yet\.Create a task in Default$/);
    const how = explained('tasks.overview.info');
    expect(how).toBe(
      'To create a task, open New task on the page of a workgroup, describe what the agent should do and press Send.',
    );
    expect(how).not.toContain('Home');
    expect(empty).not.toHaveTextContent('Home');
    fireEvent.click(screen.getByTestId('tasks.overview.create'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}`));
    expect(router.state.location.search).toBe('?new=1');
    cleanup();
    mount(t, `/o/${t.org}/tasks/all`, 'de');
    const german = await screen.findByTestId('tasks.empty');
    expect(german).not.toHaveTextContent('Start');
    const germanHow = explained('tasks.overview.info');
    expect(germanHow).toContain('Öffne „Neuer Task“ auf der Seite einer Arbeitsgruppe');
    expect(germanHow).not.toContain('Start');
    expect(screen.getByTestId('tasks.overview.create')).toHaveTextContent(/^Task in Default anlegen$/);
  });

  it('offers nothing to create to a person who writes no workgroup while the switch is on', async () => {
    const t = await world(true, { member: true });
    await t.world.batch(t.ada, [{ type: 'remove', subject: t.me.id }]);
    setLog(t.store, t.org, t.world.log!);
    mount(t, `/o/${t.org}/tasks/all`);
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent(/^There are no tasks yet\.$/);
    expect(screen.queryByTestId('tasks.overview.create')).toBeNull();
  });

  it('is the empty state of before while the switch is off, in German too', async () => {
    const t = await world(false);
    const router = mount(t, `/o/${t.org}/tasks/all`);
    expect(await screen.findByTestId('tasks.empty')).toBeInTheDocument();
    expect(explained('tasks.overview.info')).toContain('To create a task, open Home');
    expect(screen.getByTestId('tasks.overview.create')).toHaveTextContent(/^Create a task on Home$/);
    fireEvent.click(screen.getByTestId('tasks.overview.create'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}`));
    cleanup();
    mount(t, `/o/${t.org}/tasks/all`, 'de');
    expect(await screen.findByTestId('tasks.empty')).toBeInTheDocument();
    expect(explained('tasks.overview.info')).toContain('Öffne „Start“');
    expect(screen.getByTestId('tasks.overview.create')).toHaveTextContent(/^Task auf der Startseite anlegen$/);
  });
});

/** The hub's figures name the user's own subscriptions that ask for them (`owner_requests`). */
const own = (t: TaskWorld, count: number) => {
  const at = Date.parse('2026-11-21T12:00:00.000Z');
  const keys = Array.from({ length: count }, (_, index) => `0190f000-0000-7000-8000-0000000007b${index}`);
  t.client.on(FIGURES, () =>
    asked(
      at,
      keys,
      variant(
        at,
        keys.map((key) => account(key)),
      ),
    ),
  );
};

describe('the numbers of a situation on its sub-page', () => {
  it('split the number into here and the other organizations without naming a tile, which the page has not', async () => {
    const t = await world(true);
    mount(t, `/o/${t.org}/situation?show=done`);
    const scope = await screen.findByTestId('home.situation.scope');
    expect(scope).toHaveTextContent(/^2 here, 5 in other organizations – 7 together$/);
    expect(scope).toHaveAttribute('data-count', '2');
    expect(screen.getByTestId('home.situation.intro')).toContainElement(scope);
    cleanup();
    mount(t, `/o/${t.org}/situation?show=done`, 'de');
    expect(await screen.findByTestId('home.situation.scope')).toHaveTextContent(
      /^2 hier, 5 in anderen Organizations – zusammen 7$/,
    );
  });

  it('account for the subscriptions that "Needs a decision" counts on the start page with the link to them, in German too', async () => {
    const t = await world(true);
    own(t, 2);
    const { situations } = await start(t);
    fireEvent.click(situations);
    await waitFor(() => expect(tileSwitch('decision')).toHaveAttribute('data-count', '6'));
    fireEvent.click(tileSwitch('decision'));
    // the four tasks here and the two subscriptions that need their owner: the six of the link
    const scope = await screen.findByTestId('home.situation.scope');
    expect(scope).toHaveAttribute('data-count', '4');
    const link = await screen.findByTestId('home.situation.subscriptions');
    expect(link).toHaveTextContent(/^Show all 2 subscriptions that need you$/);
    // the list of exactly these ones
    expect(link).toHaveAttribute('href', '/subscriptions/all?waiting=1');
    expect(link).toHaveAttribute('data-total', '2');
    expect(screen.getByTestId('home.situation.intro')).toContainElement(link);
    cleanup();
    mount(t, `/o/${t.org}/situation?show=decision`, 'de');
    expect(await screen.findByTestId('home.situation.subscriptions')).toHaveTextContent(
      /^Alle 2 Abos anzeigen, die dich brauchen$/,
    );
    cleanup();
    // another situation counts no subscription
    mount(t, `/o/${t.org}/situation?show=answer`);
    await screen.findByTestId('home.situation.scope');
    expect(screen.queryByTestId('home.situation.subscriptions')).toBeNull();
  });

  it('leads an admin beside the own subscriptions to those of the organizations', async () => {
    const t = await world(true);
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { [START_NET_FREE]: true, org_subscriptions: true } } as never,
    }));
    setProfile(t.store, { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] });
    own(t, 1);
    const served = t.client.routes.get('GET /v1/me/attention/summary')!;
    const counted = (orgs: number | undefined) =>
      t.client.on('GET /v1/me/attention/summary', async (body, target) => ({
        ...((await served(body, target)) as object),
        org_subscription_requests: orgs,
      }));
    counted(1);
    mount(t, `/o/${t.org}/situation?show=decision`);
    const orgs = await screen.findByTestId('home.situation.subscriptions.orgs');
    expect(orgs).toHaveAttribute('href', '/subscriptions/orgs');
    expect(orgs).toHaveTextContent(/^Show the subscriptions of your organizations that need an admin$/);
    expect(await screen.findByTestId('home.situation.subscriptions')).toHaveAttribute('data-total', '1');
    cleanup();
    // an older hub does not count them: the plain way there, no word that one waits
    counted(undefined);
    mount(t, `/o/${t.org}/situation?show=decision`);
    // the store holds the answer of before until this page's own read has ended, which starts at most once a second
    // (`refreshAcross`)
    await waitFor(
      () =>
        expect(screen.getByTestId('home.situation.subscriptions.orgs')).toHaveTextContent(
          /^Subscriptions of your organizations$/,
        ),
      { timeout: 4_000 },
    );
    cleanup();
    // the hub counts none of them, whatever the tile's number is: no way there
    counted(0);
    mount(t, `/o/${t.org}/situation?show=decision`);
    await screen.findByTestId('home.situation.subscriptions');
    await waitFor(() => expect(screen.queryByTestId('home.situation.subscriptions.orgs')).toBeNull(), {
      timeout: 4_000,
    });
    cleanup();
    mount(t, `/o/${t.org}/situation?show=answer`);
    await screen.findByTestId('home.situation.scope');
    expect(screen.queryByTestId('home.situation.subscriptions.orgs')).toBeNull();
  });

  it("name an organization's only while its number is known and the user is an admin", async () => {
    const t = await world(true);
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { [START_NET_FREE]: true, org_subscriptions: true } } as never,
    }));
    setProfile(t.store, { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] });
    own(t, 1);
    const served = t.client.routes.get('GET /v1/me/attention/summary')!;
    t.client.on('GET /v1/me/attention/summary', async (body, target) => ({
      ...((await served(body, target)) as object),
      org_subscription_requests: 1,
    }));
    mount(t, `/o/${t.org}/situation?show=decision`);
    const link = await screen.findByTestId('home.situation.subscriptions.orgs');
    expect(link).toHaveTextContent(/^Show the subscriptions of your organizations that need an admin$/);
    // the next read fails: the way stays, without the word of before that one waits
    act(() => failAcross(t.store));
    expect(link).toHaveTextContent(/^Subscriptions of your organizations$/);
    act(() => putAcross(t.store, t.store.getState().attention.across!));
    expect(link).toHaveTextContent(/that need an admin$/);
    // the role ends: neither the number read before nor the way
    await t.world.admitUser(t.ada, (await actors('cara'))[0]!, 'admin');
    await t.world.batch(t.ada, [{ type: 'role', subject: t.me.id, role: 'member' }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    expect(screen.queryByTestId('home.situation.subscriptions.orgs')).toBeNull();
    expect(screen.getByTestId('home.situation.subscriptions')).toHaveAttribute('data-total', '1');
  });

  it('lead to the list without a number while the own ones are not known', async () => {
    const t = await world(true);
    // the figures cannot be read: the tile's number is not taken for the own ones
    t.client.on(FIGURES, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/situation?show=decision`);
    const link = await screen.findByTestId('home.situation.subscriptions');
    expect(link).toHaveTextContent(/^Go to the list of subscriptions$/);
    expect(link).toHaveAttribute('href', '/subscriptions/all');
    expect(link).not.toHaveAttribute('data-total');
  });

  /** A subscription starts to ask: the list and the figures are read again at once (`subscription.attention`). */
  const signal = (t: TaskWorld, day: number) =>
    act(() =>
      t.store.update('notifications', (notifications) => ({
        ...notifications,
        rows: {
          ...notifications.rows,
          [`signal-${day}`]: {
            notification_id: `signal-${day}`,
            kind: 'subscription.attention',
            created_at: `2099-01-0${day}T00:00:00.000Z`,
          } as never,
        },
      })),
    );
  const unavailable = () => {
    throw new HubError('unavailable', 503);
  };
  /** The way to the list without a number. */
  const plain = () => {
    const link = screen.getByTestId('home.situation.subscriptions');
    expect(link).toHaveTextContent(/^Go to the list of subscriptions$/);
    expect(link).toHaveAttribute('href', '/subscriptions/all');
    expect(link).not.toHaveAttribute('data-total');
  };

  it('lead an operator to the list as well while the list the figures wait for cannot be read', async () => {
    const t = await world(true);
    await operatorOf(t);
    t.client.on(LIST, unavailable);
    mount(t, `/o/${t.org}/situation?show=decision`);
    await screen.findByTestId('home.situation.subscriptions');
    plain();
    // the figures were never asked for: only the failed list says that their number is not known
    expect(t.client.of(FIGURES)).toHaveLength(0);
    // the list is there again: the way stays until the figures answer, and also when they fail
    let fail: () => void = () => undefined;
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(FIGURES, () => new Promise((_, reject) => (fail = () => reject(new HubError('unavailable', 503)))));
    signal(t, 1);
    // asked for with the rows the list names and again with its opened records: only the newest answer counts
    await waitFor(() => expect(t.client.of(FIGURES)).toHaveLength(2));
    plain();
    await act(async () => fail());
    plain();
    own(t, 2);
    signal(t, 2);
    await waitFor(() => expect(screen.getByTestId('home.situation.subscriptions')).toHaveAttribute('data-total', '2'));
    // a later list fails: the number of before counts nothing any more
    t.client.on(LIST, unavailable);
    signal(t, 3);
    await waitFor(plain);
  });

  it('lead to the list after a failed refresh, whatever number an earlier read named', async () => {
    const t = await world(true);
    own(t, 0);
    mount(t, `/o/${t.org}/situation?show=decision`);
    await waitFor(() => expect(tileSwitch('decision')).toHaveAttribute('data-count', '6'));
    await waitFor(() => expect(t.client.of(FIGURES)).toHaveLength(1));
    await act(() => new Promise<void>((done) => setTimeout(done, 50)));
    expect(screen.queryByTestId('home.situation.subscriptions')).toBeNull();
    t.client.on(FIGURES, unavailable);
    signal(t, 1);
    await waitFor(plain);
  });

  it('name no subscription where none needs its owner', async () => {
    const t = await world(true);
    const served = t.client.routes.get('GET /v1/me/attention/summary')!;
    t.client.on('GET /v1/me/attention/summary', async (body, target) => ({
      ...((await served(body, target)) as object),
      subscription_requests: 0,
    }));
    mount(t, `/o/${t.org}/situation?show=decision`);
    expect(await screen.findByTestId('home.situation.scope')).toHaveTextContent(/^4 in this organization$/);
    expect(screen.queryByTestId('home.situation.subscriptions')).toBeNull();
  });

  it("name the hub's number of this organization where no other has tasks of the situation", async () => {
    const t = await world(true);
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    const served = t.client.routes.get('GET /v1/me/attention/summary')!;
    t.client.on('GET /v1/me/attention/summary', async (body, target) => {
      await held;
      return served(body, target);
    });
    mount(t, `/o/${t.org}/situation?show=answer`);
    await screen.findByTestId('home.situation.info');
    // unknown counters: no number
    expect(screen.queryByTestId('home.situation.scope')).toBeNull();
    await act(async () => release());
    const scope = await screen.findByTestId('home.situation.scope');
    expect(scope).toHaveTextContent(/^1 in this organization$/);
    expect(scope).toHaveAttribute('data-count', '1');
    cleanup();
    // "Needs a decision": the tasks alone, as "Show all {n}" of the start page named them (the two subscriptions that
    // need their owner stand on both sides of its tile, no other organization has some)
    mount(t, `/o/${t.org}/situation?show=decision`, 'de');
    expect(await screen.findByTestId('home.situation.scope')).toHaveTextContent(/^4 in dieser Organization$/);
  });

  it('stand there while the switch is off as well: the situations have one page', async () => {
    const t = await world(false);
    mount(t, `/o/${t.org}/situation?show=done`);
    expect(await screen.findByTestId('home.situation.scope')).toHaveTextContent(
      /^2 here, 5 in other organizations – 7 together$/,
    );
  });
});

describe('the other organizations on the sub-page of every person', () => {
  it('names them with their open tasks while the switch is on, each a link to its people, in German too', async () => {
    const t = await world(true);
    const served = t.client.routes.get('GET /v1/me/attention/summary')!;
    t.client.on('GET /v1/me/attention/summary', async (body, target) => {
      const answer = (await served(body, target)) as { orgs: { org_id: string; summary: object }[] };
      return {
        ...answer,
        orgs: answer.orgs.map((entry) =>
          entry.org_id === OTHER ? { ...entry, summary: { ...entry.summary, open_total: 3 } } : entry,
        ),
      };
    });
    mount(t, `/o/${t.org}/people`);
    const elsewhere = await screen.findByTestId('overview.elsewhere');
    expect(screen.getByTestId('home.people.intro')).toContainElement(elsewhere);
    expect(within(elsewhere).getByTestId('overview.elsewhere.toggle')).toHaveTextContent('In other organizations (1)');
    fireEvent.click(within(elsewhere).getByTestId('overview.elsewhere.toggle'));
    const links = within(elsewhere).getAllByTestId('overview.elsewhere.org');
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute('href', `/o/${OTHER}/people`);
    expect(links[0]).toHaveAttribute('data-count', '3');
    expect(links[0]).toHaveTextContent(/^3 in another organization: /);
    cleanup();
    mount(t, `/o/${t.org}/people`, 'de');
    expect(
      within(await screen.findByTestId('overview.elsewhere')).getByTestId('overview.elsewhere.toggle'),
    ).toHaveTextContent('In anderen Organisationen (1)');
  });

  it('names none where no other organization has open tasks, and none while the switch is off', async () => {
    const t = await world(true);
    mount(t, `/o/${t.org}/people`);
    await screen.findByTestId('home.people.back');
    await waitFor(() => expect(t.client.of('GET /v1/me/attention/summary').length).toBeGreaterThan(0));
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    cleanup();
    const off = await world(false);
    mount(off, `/o/${off.org}/people`);
    await screen.findByTestId('home.people.back');
    expect(screen.queryByTestId('overview.elsewhere')).toBeNull();
    expect(off.client.of('GET /v1/me/attention/summary')).toHaveLength(0);
  });
});
