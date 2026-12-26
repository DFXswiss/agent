// U-WEB-work-navigation (ADR-906 section 10; WM-18): the registry of a topic's views, the list of topics with its full
// list, the shell of an open topic with its summary and page bar, and the topics in the sidebar - each with work
// management on, and off (nothing renders, nothing is read).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { setActiveOrg, setPhase } from '../../../src/core/store/slices/session';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { I18nProvider } from '../../../src/ui/i18n';
import { preloadScreens } from '../../../src/ui/lazy/screen';
import { topicsHidden } from '../../../src/ui/screens/topics/nav';
import { routes } from '../../../src/ui/screens/topics/routes';
import { Nav } from '../../../src/ui/shell/Nav';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import {
  currentView,
  servedViews,
  topicPath,
  topicViewRoutes,
  topicViews,
  type TopicView,
} from '../../../src/ui/work/topicViews';
import { putSealed, sealed, TOPIC } from '../../core/work/fixtures';
import { TopicViewsBar } from '../../../src/ui/screens/topics/TopicShell';
import { named, withoutOrgKey } from '../task-page/kit';
import { workWorld, type WorkWorld } from './world';
import { explained } from '../explained';

afterEach(cleanup);

const Screen = () => <p>view</p>;
const view = (id: string, order: number, path: string, extra: Partial<TopicView> = {}): TopicView => ({
  id,
  order,
  path,
  labelKey: `worknav.view.${id}`,
  Screen,
  ...extra,
});

/** `count` topics `Topic 00` … of the organization; `TOPIC` (key prefix SEC) is `Topic 00`. */
function topics(t: WorkWorld, count: number): string[] {
  const ids = Array.from({ length: count }, (_, index) =>
    index === 0 ? TOPIC : `0190f000-0000-7000-8000-0000000c${String(index).padStart(4, '0')}`,
  );
  putSealed(
    t.store,
    t.org,
    ids.map((id, index) =>
      sealed(t.org, 500 + index, 'topic.profile', id, { name: `Topic ${String(index).padStart(2, '0')}` }),
    ),
  );
  return ids;
}

/** A reader whom the verified log of the organization gives no right on its scope - a support person of a released
 *  workgroup (invariant 16): the signed-in person is no principal of the log. */
function asStranger(t: WorkWorld): void {
  t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
}

/** The pulls of the organization's topics (the reads of its other kinds are the base's and the names' of WM-06). */
const topicPulls = (t: WorkWorld): number =>
  t.client.of(`GET /v1/scopes/${t.org}/events`).filter((call) => call.target.includes('topic.profile')).length;

async function world(on: boolean | null = true, count = 12) {
  const t = await workWorld(on);
  named(t);
  const ids = topics(t, count);
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  return { t, ids };
}

/** The routes of the topics in the app's environment at `path`, with a stand-in for every other page. */
async function mount(t: WorkWorld, path: string, locale: Locale = 'en', extra: ReactNode = null) {
  await preloadScreens();
  const router = createMemoryRouter(
    [
      ...routes,
      { path: '/o/:org/tasks', element: <p data-testid="tasks.page" /> },
      { path: '*', element: <p data-testid="elsewhere" /> },
    ],
    { initialEntries: [path] },
  );
  render(
    <I18nProvider value={createI18n(locale)}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <RouterProvider router={router} />
        {extra}
      </AppEnvProvider>
    </I18nProvider>,
  );
  return router;
}

describe('the views of a topic', () => {
  it('registers the summary as the index and keeps the order, the paths and the features of the views', () => {
    expect(topicViews().map((item) => [item.id, item.path, item.labelKey])).toEqual([
      ['summary', '', 'worknav.view.summary'],
      // WM-20: the status board, the first view after the summary (ADR-906 section 10: Board, Backlog, Timeline, …)
      ['board', 'board', 'worknav.view.board'],
      // WM-21: the backlog, after the board
      ['backlog', 'backlog', 'worknav.view.backlog'],
      // WM-22: the timeline
      ['timeline', 'timeline', 'worknav.view.timeline'],
      // WM-15a: the automation of the topic
      ['automation', 'automation', 'worknav.view.automation'],
      // WM-19b: the settings, the last view
      ['settings', 'settings', 'worknav.view.settings'],
    ]);
    const views = topicViews({
      'b.ts': { topicViews: [view('board', 20, 'board'), view('reports', 20, 'reports', { feature: 'other' })] },
      'a.ts': { topicViews: [view('summary', 0, ''), view('backlog', 10, 'backlog')] },
    });
    expect(views.map((item) => item.id)).toEqual(['summary', 'backlog', 'board', 'reports']);
    expect(servedViews(views, (feature) => feature === WORK_MANAGEMENT).map((item) => item.id)).toEqual([
      'summary',
      'backlog',
      'board',
    ]);
    const children = topicViewRoutes(views);
    expect(children[0]).toMatchObject({ index: true, handle: { feature: WORK_MANAGEMENT } });
    expect(children[3]).toMatchObject({ path: 'reports', handle: { feature: 'other' } });
    expect(topicPath('o 1', 't')).toBe('/o/o%201/topics/t');
    expect(topicPath('o', 't', 'board')).toBe('/o/o/topics/t/board');
    expect(currentView('/o/o/topics/t', views)?.id).toBe('summary');
    expect(currentView('/o/o/topics/t/', views)?.id).toBe('summary');
    expect(currentView('/o/o/topics/t/board', views)?.id).toBe('board');
    expect(currentView('/o/o/topics/t/unknown', views)).toBeNull();
    expect(currentView('/o/o/tasks', views)).toBeNull();
  });

  it('refuses a malformed registration: a path taken twice, out of form or reserved, a list out of shape', () => {
    expect(() => topicViews({ 'a.ts': { topicViews: [view('a', 1, 'x'), view('b', 2, 'x')] } })).toThrow(
      'topic view "b": the path "x" is taken',
    );
    expect(() => topicViews({ 'a.ts': { topicViews: [view('a', 1, 'Board')] } })).toThrow('no segment of a view');
    expect(() => topicViews({ 'a.ts': { topicViews: [view('a', 1, 'all')] } })).toThrow('no segment of a view');
    expect(() => topicViews({ 'a.ts': { topicViews: [view('a', 1, 'x', { feature: 3 as never })] } })).toThrow(
      'missing or invalid export "topicViews"',
    );
    expect(() => topicViews({ 'a.ts': { topicViews: [{ id: 'a' }] } })).toThrow('missing or invalid export');
  });
});

describe('the list of topics', () => {
  it('shows the first ten topics by name with their key prefix and leads to the full list', async () => {
    const { t, ids } = await world();
    await mount(t, `/o/${t.org}/topics`);
    const list = await screen.findByTestId('topics.list');
    const links = within(list).getAllByTestId('topics.link');
    expect(links).toHaveLength(10);
    expect(links[0]).toHaveTextContent('Topic 00SEC');
    expect(links[0]).toHaveAttribute('href', `/o/${t.org}/topics/${TOPIC}`);
    expect(links[1]).toHaveTextContent('Topic 01');
    expect(within(links[1]!).queryByTestId('topics.prefix')).toBeNull();
    expect(list).toHaveAccessibleName('Topics');
    // C3: more than ten topics, "Show all {n}" with the count of the topics the reader opened (D-906-11 (a))
    expect(screen.getByTestId('topics.overview.show-all')).toHaveTextContent(/^Show all 12$/);
    fireEvent.click(screen.getByTestId('topics.overview.show-all'));
    const rows = await screen.findByTestId('topics.page.rows');
    expect(within(rows).getAllByTestId('topics.item')).toHaveLength(ids.length);
    expect(screen.getByTestId('topics.page.back')).toHaveAttribute('href', `/o/${t.org}/topics`);
  });

  it('reads the topics and their prefixes again at every visit of a page, and marks when the read is back', async () => {
    const { t } = await world();
    const keyReads = () =>
      t.client.of(`GET /v1/scopes/${t.org}/events`).filter((call) => call.target.includes('topic.key')).length;
    await mount(t, `/o/${t.org}/topics`);
    await waitFor(() => expect(screen.getByTestId('topics')).toHaveAttribute('data-read', 'true'));
    expect(topicPulls(t)).toBe(1);
    cleanup();
    await mount(t, `/o/${t.org}/topics/all`);
    await waitFor(() => expect(screen.getByTestId('topics.page.read')).toHaveAttribute('data-read', 'true'));
    cleanup();
    await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await waitFor(() => expect(screen.getByTestId('topic.shell')).toHaveAttribute('data-read', 'true'));
    // three visits, three reads of the topics and of their prefixes
    expect(topicPulls(t)).toBe(3);
    expect(keyReads()).toBeGreaterThanOrEqual(3);
  });

  it("keeps the focused topic, its element and the page's height while the visit reads the topics again", async () => {
    const { t } = await world();
    const waiting: (() => void)[] = [];
    t.client.on(
      `GET /v1/scopes/${t.org}/events`,
      () => new Promise((resolve) => waiting.push(() => resolve({ events: [], next_before: null }))),
    );
    // the topics the store holds from before show at once; the read of this visit is on its way
    await mount(t, `/o/${t.org}/topics`);
    const row = (await screen.findAllByTestId('topics.link'))[3]!;
    row.focus();
    expect(screen.getByTestId('topics')).toHaveAttribute('data-read', 'false');
    const rows = screen.getAllByTestId('topics.link').length;
    // the read comes back with a renamed topic: the same rows, the focused element kept, nothing added or removed
    await act(async () => {
      putSealed(t.store, t.org, [sealed(t.org, 900, 'topic.profile', TOPIC, { name: 'Topic 00 renamed' })]);
      waiting.forEach((release) => release());
    });
    await waitFor(() => expect(screen.getByTestId('topics')).toHaveAttribute('data-read', 'true'));
    expect(row).toHaveFocus();
    expect(row.isConnected).toBe(true);
    expect(screen.getAllByTestId('topics.link')).toHaveLength(rows);
    expect(document.activeElement).not.toBe(document.body);
  });

  it('searches the full list by key prefix and name', async () => {
    const { t } = await world();
    await mount(t, `/o/${t.org}/topics/all#q=sec`);
    const rows = await screen.findByTestId('topics.page.rows');
    await waitFor(() => expect(within(rows).getAllByTestId('topics.item')).toHaveLength(1));
    expect(within(rows).getByTestId('topics.item')).toHaveAttribute('data-topic', TOPIC);
  });

  it('shows no link to the full list for ten topics or fewer, and an empty state without one, in German', async () => {
    const few = await world(true, 3);
    await mount(few.t, `/o/${few.t.org}/topics`);
    expect(await screen.findAllByTestId('topics.link')).toHaveLength(3);
    expect(screen.queryByTestId('topics.overview.show-all')).toBeNull();
    cleanup();
    const ten = await world(true, 10);
    await mount(ten.t, `/o/${ten.t.org}/topics`);
    expect(await screen.findAllByTestId('topics.link')).toHaveLength(10);
    expect(screen.queryByTestId('topics.overview.show-all')).toBeNull();
    cleanup();
    // eleven: the first ten and "Show all 11" (C3), in German as well
    const eleven = await world(true, 11);
    await mount(eleven.t, `/o/${eleven.t.org}/topics`, 'de');
    expect(await screen.findAllByTestId('topics.link')).toHaveLength(10);
    expect(screen.getByTestId('topics.overview.show-all')).toHaveTextContent(/^Alle 11 anzeigen$/);
    expect(screen.getByTestId('topics.overview.show-all')).toHaveAttribute('href', `/o/${eleven.t.org}/topics/all`);
    cleanup();
    const none = await world(true, 0);
    await mount(none.t, `/o/${none.t.org}/topics`, 'de');
    expect(await screen.findByTestId('topics.empty')).toHaveTextContent('Es gibt noch kein Thema: Wähle');
    expect(screen.getByTestId('topics.head.title')).toHaveTextContent('Themen');
    expect(explained('topics.info')).toContain('Ein Thema fasst Tasks der Organisation zusammen.');
  });

  it('says a failed pull in the calm read state, and gives the focus to the heading once "Reload" read them', async () => {
    // the list and its full list, each its first read failed: the focus goes to the page's heading once it is read
    for (const [path, heading] of [
      ['', 'topics.head.title'],
      ['/all', 'topics.page.title'],
    ] as const) {
      const { t } = await world(true, 0);
      let fail = true;
      const waiting: (() => void)[] = [];
      t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
        if (fail) throw new HubError('unavailable', 503);
        return new Promise((resolve) => waiting.push(() => resolve({ events: [], next_before: null })));
      });
      await mount(t, `/o/${t.org}/topics${path}`);
      const failed = await screen.findByTestId('topics.failed');
      expect(failed).toHaveTextContent('The topics could not be loaded: Service unavailable');
      expect(failed).toHaveAttribute('data-code', 'unavailable');
      expect(failed).toHaveAttribute('role', 'alert');
      const reload = screen.getByTestId('topics.reload');
      expect(reload).toHaveTextContent('Reload');
      reload.focus();
      fail = false;
      fireEvent.click(reload);
      // the visit's read starts anew: the page says it loads, and is not marked read
      expect(await screen.findByTestId('topics.loading')).toHaveTextContent('Loading the topics');
      await act(async () => waiting.forEach((release) => release()));
      expect(await screen.findByTestId('topics.empty')).toBeInTheDocument();
      await waitFor(() => expect(screen.getByTestId(heading)).toHaveFocus());
      expect(topicPulls(t)).toBe(2);
      cleanup();
    }
  });

  it('orders the full list by name and by key prefix, a topic without a prefix last, in German as well', async () => {
    const { t, ids } = await world(true, 5);
    // 00 has SEC, 01 none, 02 AAA, 03 none, 04 TTT: by key AAA, SEC, TTT, then the two without a prefix in the order
    // of their names
    putSealed(t.store, t.org, [
      sealed(t.org, 910, 'topic.key', ids[2]!, { key: 'AAA', former_keys: [] }),
      sealed(t.org, 911, 'topic.key', ids[4]!, { key: 'TTT', former_keys: [] }),
    ]);
    const router = await mount(t, `/o/${t.org}/topics/all`, 'de');
    const rows = await screen.findByTestId('topics.page.rows');
    const order = () =>
      within(rows)
        .getAllByTestId('topics.item')
        .map((row) => row.getAttribute('data-topic'));
    await waitFor(() => expect(order()).toEqual(ids));
    const sort = screen.getByTestId('topics.page.sort');
    expect(
      within(sort)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Name', 'Schlüssel']);
    expect(sort).toHaveValue('name');
    fireEvent.change(sort, { target: { value: 'key' } });
    await waitFor(() => expect(order()).toEqual([ids[2], ids[0], ids[4], ids[1], ids[3]]));
    expect(router.state.location.search).toBe('?sort=key');
    // the default order leaves the address as it is
    fireEvent.change(sort, { target: { value: 'name' } });
    await waitFor(() => expect(order()).toEqual(ids));
    expect(router.state.location.search).toBe('');
  });

  it('says a failed read of this visit above the topics of an earlier read, never as the current state', async () => {
    for (const path of ['', '/all']) {
      const { t } = await world();
      let fail = true;
      t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
        if (fail) throw new HubError('unavailable', 503);
        return { events: [], next_before: null };
      });
      await mount(t, `/o/${t.org}/topics${path}`);
      const stale = await screen.findByTestId('topics.stale.failed');
      expect(stale).toHaveAttribute('role', 'alert');
      expect(stale).toHaveTextContent(
        'The topics could not be read again: Service unavailable. What you see is from the last read',
      );
      // the rows of the earlier read stay, the page is not marked read
      expect(screen.getAllByTestId(path === '' ? 'topics.link' : 'topics.item').length).toBeGreaterThan(0);
      const mark = path === '' ? screen.getByTestId('topics') : screen.getByTestId('topics.page.read');
      expect(mark).toHaveAttribute('data-read', 'false');
      const reload = screen.getByTestId('topics.stale.reload');
      reload.focus();
      fail = false;
      fireEvent.click(reload);
      await waitFor(() => expect(screen.queryByTestId('topics.stale.failed')).toBeNull());
      await waitFor(() => expect(mark).toHaveAttribute('data-read', 'true'));
      await waitFor(() =>
        expect(screen.getByTestId(path === '' ? 'topics.head.title' : 'topics.page.title')).toHaveFocus(),
      );
      cleanup();
    }
  });

  it('shows the loading state while the topics are pulled, then the list', async () => {
    const { t } = await world(true, 0);
    const waiting: (() => void)[] = [];
    t.client.on(
      `GET /v1/scopes/${t.org}/events`,
      () => new Promise((resolve) => waiting.push(() => resolve({ events: [], next_before: null }))),
    );
    await mount(t, `/o/${t.org}/topics/all`);
    expect(await screen.findByTestId('topics.loading')).toHaveTextContent('Loading the topics');
    await act(async () => waiting.forEach((release) => release()));
    expect(await screen.findByTestId('topics.empty')).toBeInTheDocument();
  });
});

describe('the shell of a topic', () => {
  it('opens the summary of the topic with its key prefix, its tasks and the page bar of its views', async () => {
    const { t } = await world();
    const router = await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    const shell = await screen.findByTestId('topic.shell');
    expect(shell).toHaveAttribute('data-topic', TOPIC);
    expect(screen.getByTestId('topic.summary.head.title')).toHaveTextContent('Topic 00');
    expect(screen.getByTestId('topic.summary.prefix')).toHaveTextContent('SEC');
    const bar = screen.getByTestId('topic.views');
    expect(bar).toHaveAccessibleName('Views of the topic Topic 00');
    expect(bar).toHaveClass('lg:hidden');
    expect(screen.getByTestId('topic.views.summary')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('topic.views.summary')).toHaveTextContent('Summary');
    fireEvent.click(screen.getByTestId('topic.summary.tasks'));
    await waitFor(() => expect(router.state.location.search).toBe(`?topic=${TOPIC}`));
    expect(screen.getByTestId('tasks.page')).toBeInTheDocument();
  });

  it('says a topic without keys, and a topic the organization does not hold', async () => {
    const { t, ids } = await world(true, 2);
    await mount(t, `/o/${t.org}/topics/${ids[1]}`);
    expect(await screen.findByTestId('topic.summary.prefix')).toHaveTextContent('No keys');
    cleanup();
    await mount(t, `/o/${t.org}/topics/0190f000-0000-7000-8000-00000000dead`);
    expect(await screen.findByTestId('topic.shell.unknown')).toHaveTextContent('This organization has no such topic.');
    expect(screen.getByTestId('topic.shell.back')).toHaveAttribute('href', `/o/${t.org}/topics`);
  });

  it('says a failed pull in the calm read state, and opens the topic once "Reload" read it', async () => {
    const t = await workWorld();
    named(t);
    let fail = true;
    const waiting: (() => void)[] = [];
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return new Promise((resolve) => waiting.push(() => resolve({ events: [], next_before: null })));
    });
    await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    expect(await screen.findByTestId('topic.shell.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('topic.shell.failure.failed')).toHaveTextContent('The topics could not be loaded');
    expect(screen.getByTestId('topic.shell.back')).toHaveAttribute('href', `/o/${t.org}/topics`);
    screen.getByTestId('topic.shell.failure.reload').focus();
    fail = false;
    fireEvent.click(screen.getByTestId('topic.shell.failure.reload'));
    // the visit's read starts anew: the shell shows its loading frame meanwhile
    await waitFor(() => expect(screen.queryByTestId('topic.shell.failed')).toBeNull());
    expect(topicPulls(t)).toBe(2);
    await act(async () => {
      topics(t, 1);
      waiting.forEach((release) => release());
    });
    expect(await screen.findByTestId('topic.summary')).toBeInTheDocument();
    // the failed page had no heading; the focus goes to the heading of the summary that replaced it, not the body
    await waitFor(() => expect(screen.getByTestId('topic.summary.head.title')).toHaveFocus());
  });

  it('gives the focus to the content inside the shell while the heading is not there yet, then to the heading', async () => {
    const t = await workWorld();
    named(t);
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: null };
    });
    // the shell's content container of the layout, as in the app
    const content = document.createElement('div');
    content.id = 'content';
    content.tabIndex = -1;
    document.body.append(content);
    await preloadScreens();
    const router = createMemoryRouter([...routes, { path: '*', element: <p data-testid="elsewhere" /> }], {
      initialEntries: [`/o/${t.org}/topics/${TOPIC}`],
    });
    render(
      <I18nProvider value={createI18n('en')}>
        <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
          <RouterProvider router={router} />
        </AppEnvProvider>
      </I18nProvider>,
      { container: content },
    );
    expect(await screen.findByTestId('topic.shell.failed')).toBeInTheDocument();
    screen.getByTestId('topic.shell.failure.reload').focus();
    fail = false;
    // the read comes back with no such topic first: the page has no heading, so the content takes the focus
    fireEvent.click(screen.getByTestId('topic.shell.failure.reload'));
    expect(await screen.findByTestId('topic.shell.unknown')).toBeInTheDocument();
    await waitFor(() => expect(content).toHaveFocus());
    // the topic arrives later: its heading takes the focus from the content
    act(() => topics(t, 1));
    await waitFor(() => expect(screen.getByTestId('topic.summary.head.title')).toHaveFocus());
    cleanup();
    content.remove();
  });

  it('names every view in the page bar and marks the one of the address', async () => {
    const t = await workWorld();
    const views = [view('summary', 0, ''), view('board', 10, 'board')];
    const context = { org: t.org, topic: TOPIC, name: 'Payments', prefix: null };
    const router = createMemoryRouter([{ path: '*', element: <TopicViewsBar context={context} views={views} /> }], {
      initialEntries: [`/o/${t.org}/topics/${TOPIC}/board`],
    });
    render(
      <I18nProvider value={createI18n('en')}>
        <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
          <RouterProvider router={router} />
        </AppEnvProvider>
      </I18nProvider>,
    );
    expect(screen.getByTestId('topic.views.board')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('topic.views.board')).toHaveAttribute('href', `/o/${t.org}/topics/${TOPIC}/board`);
    expect(screen.getByTestId('topic.views.summary')).not.toHaveAttribute('aria-current');
  });

  it('says a failed read of this visit above the view of a topic known from an earlier read', async () => {
    const { t } = await world();
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: null };
    });
    await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    const stale = await screen.findByTestId('topic.shell.stale.failed');
    expect(stale).toHaveTextContent('may be out of date');
    // the topic of the earlier read stays, its view below; the shell is not marked read
    expect(screen.getByTestId('topic.summary')).toBeInTheDocument();
    expect(screen.getByTestId('topic.shell')).toHaveAttribute('data-read', 'false');
    screen.getByTestId('topic.shell.stale.reload').focus();
    fail = false;
    fireEvent.click(screen.getByTestId('topic.shell.stale.reload'));
    await waitFor(() => expect(screen.getByTestId('topic.shell')).toHaveAttribute('data-read', 'true'));
    expect(screen.queryByTestId('topic.shell.stale.failed')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('topic.summary.head.title')).toHaveFocus());
  });

  it('reads the topics again when the person goes from one topic to another', async () => {
    const { t, ids } = await world();
    const router = await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await waitFor(() => expect(screen.getByTestId('topic.shell')).toHaveAttribute('data-read', 'true'));
    expect(topicPulls(t)).toBe(1);
    await act(async () => {
      await router.navigate(`/o/${t.org}/topics/${ids[1]}`);
    });
    await waitFor(() => expect(screen.getByTestId('topic.shell')).toHaveAttribute('data-topic', ids[1]));
    await waitFor(() => expect(screen.getByTestId('topic.shell')).toHaveAttribute('data-read', 'true'));
    expect(topicPulls(t)).toBe(2);
  });

  it('shows the frame while the verified log of the organization is not read yet, and reads nothing', async () => {
    const t = await workWorld();
    withoutOrgKey(t);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    expect(await screen.findByTestId('screen.loading')).toBeInTheDocument();
    expect(topicPulls(t)).toBe(0);
  });

  it("reads nothing for a reader who cannot open the organization's sealed events, and says so (invariant 16)", async () => {
    const t = await workWorld();
    asStranger(t);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    // the shell: no such topic for this reader, with the way to the list - never "loading"
    await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    expect(await screen.findByTestId('topic.shell.unknown')).toHaveTextContent('This organization has no such topic.');
    expect(screen.queryByTestId('screen.loading')).toBeNull();
    cleanup();
    // the list and its full list: the empty state
    await mount(t, `/o/${t.org}/topics`);
    expect(await screen.findByTestId('topics.empty')).toBeInTheDocument();
    expect(screen.getByTestId('topics')).toHaveAttribute('data-read', 'true');
    expect(screen.queryByTestId('topics.loading')).toBeNull();
    cleanup();
    await mount(t, `/o/${t.org}/topics/all`);
    expect(await screen.findByTestId('topics.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('topics.loading')).toBeNull();
    expect(topicPulls(t)).toBe(0);
  });

  it('hides the entry of the topics for a reader without the organization scope, and until work management is on', async () => {
    const { t } = await world();
    setActiveOrg(t.store, t.org);
    expect(topicsHidden(t.store.getState())).toBe(false);
    act(() => setActiveOrg(t.store, null));
    expect(topicsHidden(t.store.getState())).toBe(false);
    const off = await world(false);
    expect(topicsHidden(off.t.store.getState())).toBe(true);
    // a log not read yet hides nothing; a log that gives no right on the organization's scope hides the entry
    const unread = await workWorld();
    withoutOrgKey(unread);
    setActiveOrg(unread.store, unread.org);
    expect(topicsHidden(unread.store.getState())).toBe(false);
    const support = await workWorld();
    asStranger(support);
    setActiveOrg(support.store, support.org);
    expect(topicsHidden(support.store.getState())).toBe(true);
  });

  it('shows the frame while the topics are first pulled', async () => {
    const t = await workWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => new Promise(() => undefined));
    await mount(t, `/o/${t.org}/topics/${TOPIC}`);
    expect(await screen.findByTestId('screen.loading')).toBeInTheDocument();
  });
});

describe('the topics in the sidebar', () => {
  async function sidebar(t: WorkWorld, path: string) {
    setPhase(t.store, 'unlocked');
    setActiveOrg(t.store, t.org);
    const element = (
      <Nav
        entries={[{ id: 'tasks', order: 15, to: '/o/:org/tasks', labelKey: 'shell.page.tasks', category: 'work' }]}
      />
    );
    const router = createMemoryRouter([{ path: '*', element }], { initialEntries: [path] });
    render(
      <I18nProvider value={createI18n('en')}>
        <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
          <RouterProvider router={router} />
        </AppEnvProvider>
      </I18nProvider>,
    );
    return router;
  }

  it('lists the first eight topics and "All topics", and the open topic with its views', async () => {
    const { t, ids } = await world();
    await sidebar(t, `/o/${t.org}/tasks`);
    const section = await screen.findByTestId('shell.sidebar.topics');
    expect(section).toHaveAccessibleName('Topics');
    expect(within(section).getAllByTestId('shell.sidebar.topic')).toHaveLength(8);
    expect(within(section).getAllByTestId('shell.sidebar.topic')[0]).toHaveTextContent('Topic 00SEC');
    expect(within(section).queryByTestId('shell.sidebar.views')).toBeNull();
    expect(screen.getByTestId('shell.sidebar.topics.all')).toHaveAttribute('href', `/o/${t.org}/topics`);
    expect(screen.getByTestId('shell.sidebar.topics.all')).not.toHaveAttribute('aria-current');
    cleanup();
    // the open topic is listed also beyond the first eight, with its views below it
    await sidebar(t, `/o/${t.org}/topics/${ids[10]}`);
    const open = await screen.findAllByTestId('shell.sidebar.topic');
    expect(open).toHaveLength(9);
    expect(open[8]).toHaveAttribute('aria-current', 'true');
    expect(open[8]).toHaveTextContent('Topic 10');
    const views = screen.getByTestId('shell.sidebar.views');
    expect(views).toHaveAccessibleName('Views of the topic Topic 10');
    expect(within(views).getByTestId('shell.sidebar.view.summary')).toHaveAttribute('aria-current', 'page');
    cleanup();
    await sidebar(t, `/o/${t.org}/topics`);
    expect(await screen.findByTestId('shell.sidebar.topics.all')).toHaveAttribute('aria-current', 'page');
    cleanup();
    // an address below the topic that is no view of it marks no view
    await sidebar(t, `/o/${t.org}/topics/${TOPIC}/unknown`);
    expect(await screen.findByTestId('shell.sidebar.view.summary')).not.toHaveAttribute('aria-current');
  });

  it('names no organization at the foot and lists no topic without an active organization', async () => {
    const { t } = await world();
    putSealed(t.store, t.org, [sealed(t.org, 950, 'org.profile', t.org, { name: 'Acme' })]);
    await sidebar(t, `/settings`);
    // with the active organization its name stands at the foot
    expect(await screen.findByTestId('shell.sidebar.person.org')).toHaveTextContent('Acme');
    act(() => setActiveOrg(t.store, null));
    await waitFor(() => expect(screen.queryByTestId('shell.sidebar.person.org')).toBeNull());
    expect(screen.queryByTestId('shell.sidebar.topics')).toBeNull();
    expect(screen.getByTestId('shell.sidebar.person')).toBeInTheDocument();
  });

  it("shows no section of topics and reads nothing for a reader without the organization's scope", async () => {
    const t = await workWorld();
    asStranger(t);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await sidebar(t, `/o/${t.org}/tasks`);
    expect(await screen.findByTestId('shell.sidebar.workgroups')).toBeInTheDocument();
    // the section is loaded on first use; give it the time, then it shows nothing
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(screen.queryByTestId('shell.sidebar.topics')).toBeNull();
    expect(topicPulls(t)).toBe(0);
  });

  it('shows no topic and reads nothing while work management is off or on a hub from before it', async () => {
    for (const on of [false, null]) {
      const { t } = await world(on);
      await sidebar(t, `/o/${t.org}/tasks`);
      expect(await screen.findByTestId('shell.sidebar.workgroups')).toBeInTheDocument();
      expect(screen.queryByTestId('shell.sidebar.topics')).toBeNull();
      expect(topicPulls(t)).toBe(0);
      cleanup();
    }
  });
});
