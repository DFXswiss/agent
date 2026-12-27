// U-WEB-work-header (ADR-906 section 10, "Top bar" and "Create from everywhere"; WM-18): the search of the header - a key
// through the hub's resolution, a number through the hub's query, a title to the title search of the task overview, the
// keyboard of its listbox and the same words for a task that does not exist and one the reader cannot read - and
// "Create", the one capture form preset from the page, with type and parent written after the capture; with work
// management off the header shows neither and the capture form is as before.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import navDe from '../../../src/core/i18n/lazy/worknav.de.json';
import navEn from '../../../src/core/i18n/lazy/worknav.en.json';
import { HubError } from '../../../src/core/net/signedFetch';
import { setConfig } from '../../../src/core/store/slices/config';
import { addKeys, ensureOrg, setLog } from '../../../src/core/store/slices/orgs';
import { setActiveOrg } from '../../../src/core/store/slices/session';
import { idOf, World } from '../../core/log/world';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { I18nProvider } from '../../../src/ui/i18n';
import { type CaptureDraft, CaptureForm } from '../../../src/ui/screens/tasks/CaptureForm';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { headerItem, WorkActions } from '../../../src/ui/shell/header/work';
import { keepCapture, SEARCH_REST_MS, SearchBox } from '../../../src/ui/work/HeaderWork';
import { accept } from '../ticketing-kit';
import { putSealed, sealed, switched, TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { held, named, titled, withoutOrgKey } from '../task-page/kit';
import { workWorld, type WorkWorld } from './world';
import { explained } from '../explained';

afterEach(cleanup);

const E1 = '0190f000-0000-7000-8000-00000000e0e1';
const S1 = '0190f000-0000-7000-8000-00000000e0f1';
const OTHER = '0190f000-0000-7000-8000-00000000c0c2';

function task(t: WorkWorld, id: string, fields: Record<string, unknown>, title: string): TaskRow {
  const row = taskRow(t, { task_id: id, ...fields }) as TaskRow;
  putTasks(t.store, [row]);
  titled(t, id, title);
  return row;
}

async function world(on: boolean | null = true) {
  const t = await workWorld(on);
  named(t);
  putSealed(t.store, t.org, [
    sealed(t.org, 600, 'topic.profile', TOPIC, { name: 'Payments' }),
    sealed(t.org, 601, 'topic.profile', OTHER, { name: 'Onboarding' }),
  ]);
  setActiveOrg(t.store, t.org);
  for (const scope of [t.org, t.wg])
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({ types: [] }));
  t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
  const epic = task(
    t,
    E1,
    { issue_type: 'epic', number: 21, topic_id: TOPIC, key: { topic_id: TOPIC, number: 21 } },
    'Checkout',
  );
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
    const where = JSON.parse(new URL(target, 'https://x').searchParams.get('query')!).where as Record<string, unknown>;
    const number = (where as { value?: unknown }).value;
    if ((where as { field?: string }).field === 'number')
      return { tasks: number === 21 ? [epic] : [], next_before: null };
    return { tasks: [epic], next_before: null };
  });
  // the count of a number grouped by workgroup: the world's workgroup holds every number but 5
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => {
    const where = JSON.parse(new URL(target, 'https://x').searchParams.get('query')!).where as { value?: unknown };
    const values = where.value === 5 ? [] : [{ value: t.wg, count: 1 }];
    return { total: values.length, groups: { field: 'workgroup', values, complete: true } };
  });
  return { t, epic };
}

/** `node` at `path`; with `frame` it stands beside every page, as the header does, and stays after a jump. */
function mount(t: WorkWorld, path: string, node = <WorkActions />, frame = false) {
  const pages = [
    { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
    { path: '/o/:org/tasks', element: <p data-testid="tasks.page" /> },
    { path: '*', element: frame ? <p data-testid="other.page" /> : node },
  ];
  const routes = frame
    ? [
        {
          element: (
            <>
              {node}
              <Outlet />
            </>
          ),
          children: pages,
        },
      ]
    : pages;
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <I18nProvider value={createI18n('en')}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <RouterProvider router={router} />
      </AppEnvProvider>
    </I18nProvider>,
  );
  return router;
}

const field = () => screen.getByTestId('work.search.field');
const options = () => screen.queryAllByTestId('work.search.option');
const type = (text: string) => {
  fireEvent.focus(field());
  fireEvent.change(field(), { target: { value: text } });
};

describe('the header item', () => {
  it('shows the search and "Create" while work management is on, nothing while it is off', async () => {
    expect(headerItem).toMatchObject({ id: 'work', order: 12 });
    const { t } = await world();
    mount(t, `/o/${t.org}/tasks/x`);
    expect(await screen.findByTestId('work.header')).toBeInTheDocument();
    expect(screen.getByTestId('work.create')).toHaveAccessibleName('Create');
    // hovered darker, never lighter: an opacity on the primary blue (4.55:1 with white) fails the label's contrast
    expect(screen.getByTestId('work.create').className).toContain('hover:bg-blue-800');
    expect(screen.getByTestId('work.create').className).not.toContain('opacity');
    expect(screen.getByTestId('work.search.open')).toHaveAccessibleName('Search tasks');
    cleanup();
    for (const on of [false, null]) {
      const off = await world(on);
      mount(off.t, `/o/${off.t.org}/x`);
      await act(async () => undefined);
      expect(screen.queryByTestId('work.header')).toBeNull();
      cleanup();
    }
    // without an active organization neither
    const none = await world();
    setActiveOrg(none.t.store, null);
    mount(none.t, '/x');
    await act(async () => undefined);
    expect(screen.queryByTestId('work.header')).toBeNull();
  });
});

describe('the header search', () => {
  it('opens a task by its key through the hub, with the keyboard', async () => {
    const { t, epic } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/21`, () => ({ task_id: E1, current: true }));
    t.client.on(`GET /v1/tasks/${E1}`, () => ({ task: epic, sessions: [] }));
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('sec-21');
    expect(field()).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('work.search.status')).toHaveTextContent('Searching …');
    await waitFor(() => expect(options()).toHaveLength(1));
    expect(options()[0]).toHaveTextContent('Open SEC-21 Checkout');
    expect(options()[0]).toHaveAttribute('aria-selected', 'true');
    expect(field()).toHaveAttribute('aria-activedescendant', options()[0]!.id);
    expect(screen.getByRole('listbox')).toHaveAccessibleName('Search results');
    fireEvent.keyDown(field(), { key: 'ArrowDown' });
    fireEvent.keyDown(field(), { key: 'ArrowUp' });
    fireEvent.keyDown(field(), { key: 'Enter' });
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${E1}`));
  });

  it('says a key of no task and one of a task the reader cannot read with the same words, and offers the titles', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/77`, () => {
      throw new HubError('not_found', 404);
    });
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('SEC-77');
    await waitFor(() =>
      expect(screen.getByTestId('work.search.status')).toHaveTextContent('SEC-77 names no task you can read.'),
    );
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "SEC-77"']);
    await waitFor(() => expect(screen.getByTestId('work.search.live')).toHaveTextContent('SEC-77 names no task'));
  });

  it('says a former key', async () => {
    const { t, epic } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/21`, () => ({ task_id: E1, current: false }));
    t.client.on(`GET /v1/tasks/${E1}`, () => ({ task: epic, sessions: [] }));
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('SEC-21');
    await waitFor(() => expect(screen.getByTestId('work.search.status')).toHaveTextContent('SEC-21 is a former key'));
  });

  it('opens a task by its number: the row the store holds, else the hub answers it', async () => {
    const { t } = await world();
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('#21');
    await waitFor(() => expect(options()).toHaveLength(1));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(0);
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)).toHaveLength(0);
    expect(options()[0]).toHaveTextContent('Open SEC-21 Checkout');
    fireEvent.click(options()[0]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${E1}`));
    cleanup();
    // a number the store does not hold is the hub's query; none it answers is said, with the titles to search
    const second = await world();
    mount(second.t, `/o/${second.t.org}/x`, <SearchBox org={second.t.org} />);
    type('5');
    await waitFor(() =>
      expect(screen.getByTestId('work.search.status')).toHaveTextContent('No task #5 that you can read.'),
    );
    // one request, whatever the reader's workgroups: the count names none
    expect(second.t.client.of(`GET /v1/orgs/${second.t.org}/tasks/counts`)).toHaveLength(1);
    expect(second.t.client.of(`GET /v1/workgroups/${second.t.wg}/tasks`)).toHaveLength(0);
    expect(options()).toHaveLength(1);
    second.t.client.on(`GET /v1/workgroups/${second.t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    type('6');
    await waitFor(() => expect(screen.getByTestId('work.search.status')).toHaveTextContent('The search failed'));
    expect(options()).toHaveLength(0);
    // a task the hub named that the store no longer holds (a sign-out meanwhile) is offered no more
    const late = taskRow(second.t, { task_id: S1, number: 8 }) as TaskRow;
    second.t.client.on(`GET /v1/workgroups/${second.t.wg}/tasks`, () => ({ tasks: [late], next_before: null }));
    const before = second.t.client.calls.length;
    type('8');
    await waitFor(() => expect(options()).toHaveLength(1));
    // two requests: the count, then the one workgroup it named
    expect(second.t.client.calls.slice(before).map((call) => `${call.method} ${call.target.split('?')[0]}`)).toEqual([
      `GET /v1/orgs/${second.t.org}/tasks/counts`,
      `GET /v1/workgroups/${second.t.wg}/tasks`,
    ]);
    act(() =>
      second.t.store.update('tasks', (tasks) => {
        const { [S1]: _gone, ...rest } = tasks.tasks;
        return { ...tasks, tasks: rest };
      }),
    );
    expect(options()).toHaveLength(0);
    // nothing to choose: a calm sentence of its own, no count and no word about the arrow keys
    expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^No results\.$/);
    expect(navEn['search.options.none']).toBe('No results.');
    expect(navDe['search.options.none']).toBe('Keine Ergebnisse.');
  });

  it('leads a title to the title search of the task overview, and closes with Escape', async () => {
    const { t } = await world();
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    // an empty field opens nothing and Enter does nothing
    fireEvent.focus(field());
    fireEvent.keyDown(field(), { key: 'Enter' });
    fireEvent.keyDown(field(), { key: 'ArrowDown' });
    expect(field()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.blur(field());
    type('login form');
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "login form"']);
    // the singular form of one option
    expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^1 result\. Press Enter to open it\.$/);
    // other keys leave the listbox as it is
    fireEvent.keyDown(field(), { key: 'a' });
    expect(field()).toHaveAttribute('aria-expanded', 'true');
    // a press on an option keeps the focus in the field (its default is prevented)
    expect(fireEvent.mouseDown(options()[0]!)).toBe(false);
    fireEvent.keyDown(field(), { key: 'Escape' });
    expect(field()).toHaveAttribute('aria-expanded', 'false');
    // a second Escape is the dialog's (on a phone): the field does not take it
    expect(fireEvent.keyDown(field(), { key: 'Escape' })).toBe(true);
    fireEvent.keyDown(field(), { key: 'ArrowDown' });
    expect(field()).toHaveAttribute('aria-expanded', 'true');
    fireEvent.keyDown(field(), { key: 'Enter' });
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/tasks`));
    expect(router.state.location.hash).toBe('#q=login+form');
  });

  it('leads a query to the query field of the task overview, resolved with the names of the organization (WM-11b)', async () => {
    const { t } = await world();
    // beside every page, as the header is, so the field stays after the jump
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />, true);
    expect(field()).toHaveAttribute('placeholder', 'Key, number, title or query');
    type('topic = Payments AND urgency = high');
    // the names are read first: nothing is offered before the query is resolved with them
    expect(screen.getByTestId('work.search.status')).toHaveTextContent('Searching …');
    expect(options()).toHaveLength(0);
    await waitFor(() =>
      expect(options().map((item) => item.textContent)).toEqual(['Find the tasks of this query on the task overview']),
    );
    expect(field()).toHaveAttribute('aria-invalid', 'false');
    expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^1 result\. Press Enter to open it\.$/);
    await waitFor(() => expect(screen.getByTestId('work.search.live')).toHaveTextContent('1 result'));
    fireEvent.keyDown(field(), { key: 'Enter' });
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/tasks`));
    // the text stands only in the fragment, which a browser never sends; no request names it or a name of it
    expect(router.state.location.hash).toBe('#query=topic+%3D+Payments+AND+urgency+%3D+high');
    expect(router.state.location.search).toBe('');
    for (const call of t.client.calls) {
      expect(call.target).not.toMatch(/Payments|urgency|query=/);
      expect(JSON.stringify(call.body ?? null)).not.toContain('Payments');
    }
    // the header evaluates no query: it asks the hub for no task list or count
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(0);
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)).toHaveLength(0);
    // the field is empty again and closed
    expect(field()).toHaveValue('');
    expect(field()).toHaveAttribute('aria-expanded', 'false');
  });

  it('waits for the keys a query writes, resolved by the hub, before it offers the query (WM-11b)', async () => {
    const { t, epic } = await world();
    let release = () => undefined as void;
    t.client.on(
      `GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/21`,
      () =>
        new Promise((resolve) => {
          release = () => resolve({ task_id: E1, current: true });
        }),
    );
    t.client.on(`GET /v1/tasks/${E1}`, () => ({ task: epic, sessions: [] }));
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('parent = SEC-21');
    await waitFor(() => expect(t.client.calls.some((call) => call.target.includes('/keys/21'))).toBe(true));
    expect(screen.getByTestId('work.search.status')).toHaveTextContent('Searching …');
    expect(options()).toHaveLength(0);
    act(() => release());
    await waitFor(() => expect(options()).toHaveLength(1));
    fireEvent.click(options()[0]!);
    await waitFor(() => expect(router.state.location.hash).toBe('#query=parent+%3D+SEC-21'));
  });

  it('says a query the parser refuses, announces it, marks the field and offers only the title search (WM-11b)', async () => {
    const { t } = await world();
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    const before = t.client.calls.length;
    type('status = ');
    const status = screen.getByTestId('work.search.status');
    expect(status).toHaveTextContent(
      /^This is no query: The query ends where more must follow \(at character \d+\)\. 1 result\. Press Enter to open it\.$/,
    );
    expect(field()).toHaveAttribute('aria-invalid', 'true');
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "status ="']);
    await waitFor(() => expect(screen.getByTestId('work.search.live')).toHaveTextContent('This is no query'));
    // a text the parser refuses reads no names
    expect(t.client.calls.slice(before)).toEqual([]);
    // Escape closes the listbox only: the field keeps the refused text and its mark
    fireEvent.keyDown(field(), { key: 'Escape' });
    expect(field()).toHaveAttribute('aria-expanded', 'false');
    expect(field()).toHaveValue('status = ');
    expect(field()).toHaveAttribute('aria-invalid', 'true');
    fireEvent.keyDown(field(), { key: 'Enter' });
    // never led to the query field: only the title search of the same text
    await waitFor(() => expect(router.state.location.hash).toBe('#q=status+%3D'));
  });

  it('says a query the resolver refuses with the field it concerns, never leads it on (WM-11b)', async () => {
    const { t } = await world();
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('topic = Nowhere');
    await waitFor(() =>
      expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^This is no query: No such name \(topic\)\./),
    );
    expect(field()).toHaveAttribute('aria-invalid', 'true');
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "topic = Nowhere"']);
    fireEvent.keyDown(field(), { key: 'Enter' });
    await waitFor(() => expect(router.state.location.hash).toBe('#q=topic+%3D+Nowhere'));
  });

  it('keeps the title search first for a lower-case query without a mark, the query second (WM-11b)', async () => {
    const { t } = await world();
    const router = mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />, true);
    type('urgency is empty');
    // the title search is there at once, as before WM-11b, and the status counts it; the query waits for the names
    expect(options().map((item) => item.textContent)).toEqual([
      'Search the titles of all tasks for "urgency is empty"',
    ]);
    expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^1 result\. Press Enter to open it\.$/);
    await waitFor(() =>
      expect(options().map((item) => item.textContent)).toEqual([
        'Search the titles of all tasks for "urgency is empty"',
        'Find the tasks of this query on the task overview',
      ]),
    );
    expect(screen.getByTestId('work.search.status')).toHaveTextContent(
      /^2 results\. Use the arrow keys to choose one and Enter to open it\.$/,
    );
    await waitFor(() => expect(screen.getByTestId('work.search.live')).toHaveTextContent('2 results'));
    expect(field()).toHaveAttribute('aria-invalid', 'false');
    // Enter takes the first option: the title search, as for any title
    fireEvent.keyDown(field(), { key: 'Enter' });
    await waitFor(() => expect(router.state.location.hash).toBe('#q=urgency+is+empty'));
    // the second option leads the query on
    type('order by urgency');
    await waitFor(() => expect(options()).toHaveLength(2));
    fireEvent.keyDown(field(), { key: 'ArrowDown' });
    expect(options()[1]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(field(), { key: 'Enter' });
    await waitFor(() => expect(router.state.location.hash).toBe('#query=order+by+urgency'));
  });

  it('never says an unmarked text the resolver refuses as a refused query: it is a title (WM-11b)', async () => {
    const { t } = await world();
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('this is empty');
    await waitFor(() => expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^1 result\./));
    expect(screen.getByTestId('work.search.status')).not.toHaveTextContent('This is no query');
    expect(field()).toHaveAttribute('aria-invalid', 'false');
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "this is empty"']);
    await waitFor(() => expect(screen.getByTestId('work.search.live')).toHaveTextContent('1 result'));
    expect(screen.getByTestId('work.search.live')).not.toHaveTextContent('This is no query');
  });

  it('offers an unmarked text as a title only when the names could not be read, without a word of a query (WM-11b)', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('urgency is empty');
    await waitFor(() => expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^1 result\./));
    expect(screen.getByTestId('work.search.status')).not.toHaveTextContent('could not be read');
    expect(options().map((item) => item.textContent)).toEqual([
      'Search the titles of all tasks for "urgency is empty"',
    ]);
  });

  it('says when the names a query reads could not be read, and offers the title search (WM-11b)', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('urgency = high');
    await waitFor(() =>
      expect(screen.getByTestId('work.search.status')).toHaveTextContent(
        /^The names of the organization could not be read, so the query cannot be checked\. 1 result\./,
      ),
    );
    expect(field()).toHaveAttribute('aria-invalid', 'false');
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "urgency = high"']);
  });

  it('ends the wait for a log not verified yet with the title search, and offers the query once it is (WM-11b)', async () => {
    const { t } = await world();
    const log = t.store.getState().orgs.byId[t.org]!.log!;
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('urgency = high');
    // while the names are read the search runs; once they are read and the log is still not verified (its read is
    // tried again with a pause), the wait ends: the status says why and the title search is offered, never searching
    // for good
    expect(screen.getByTestId('work.search.status')).toHaveTextContent('Searching …');
    expect(options()).toHaveLength(0);
    await waitFor(() =>
      expect(screen.getByTestId('work.search.status')).toHaveTextContent(
        /^The names of the organization are still being checked, so the query cannot be checked yet\. 1 result\./,
      ),
    );
    expect(field()).toHaveAttribute('aria-invalid', 'false');
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "urgency = high"']);
    await waitFor(() => expect(screen.getByTestId('work.search.live')).toHaveTextContent('still being checked'));
    // an unmarked text meanwhile offers its title search and counts it, never searching for good
    type('urgency is empty');
    expect(options().map((item) => item.textContent)).toEqual([
      'Search the titles of all tasks for "urgency is empty"',
    ]);
    expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^1 result\. Press Enter to open it\.$/);
    await waitFor(() => expect(screen.getByTestId('work.search.live')).toHaveTextContent('1 result'));
    type('urgency = high');
    act(() => setLog(t.store, t.org, log));
    // the verified log names the people: the query is resolved and offered, the one option
    await waitFor(() =>
      expect(options().map((item) => item.textContent)).toEqual(['Find the tasks of this query on the task overview']),
    );
  });

  it('reads no profiles of the organization at rest, for a title, a key or a number - only for a query (WM-11b)', async () => {
    const { t, epic } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/21`, () => ({ task_id: E1, current: true }));
    t.client.on(`GET /v1/tasks/${E1}`, () => ({ task: epic, sessions: [] }));
    const profiles = () => t.client.calls.filter((call) => call.target.includes('member.profile'));
    const before = profiles().length;
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    // at rest, the log of the organization verified
    await act(async () => new Promise((resolve) => setTimeout(resolve, SEARCH_REST_MS + 50)));
    expect(profiles()).toHaveLength(before);
    for (const text of ['login form', 'SEC-21', '#21', '5']) {
      type(text);
      await act(async () => new Promise((resolve) => setTimeout(resolve, SEARCH_REST_MS + 50)));
      expect(profiles(), text).toHaveLength(before);
    }
    // a query reads them, for the query
    type('urgency = high');
    await waitFor(() => expect(profiles().length).toBeGreaterThan(before));
    await waitFor(() => expect(options()).toHaveLength(1));
  });

  it('ends with the title search when the log of the organization was refused, never searching for good (WM-11b)', async () => {
    const { t } = await world();
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: {
        ...orgs.byId,
        [t.org]: { ...orgs.byId[t.org]!, log: null, blocked: { code: 'signature_invalid' } as never },
      },
    }));
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('urgency = high');
    await waitFor(() =>
      expect(screen.getByTestId('work.search.status')).toHaveTextContent(
        /^The names of the organization could not be read, so the query cannot be checked\. 1 result\./,
      ),
    );
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "urgency = high"']);
    // an unmarked text offers its title search at once and keeps it
    type('urgency is empty');
    expect(options().map((item) => item.textContent)).toEqual([
      'Search the titles of all tasks for "urgency is empty"',
    ]);
    await waitFor(() => expect(screen.getByTestId('work.search.status')).toHaveTextContent(/^1 result\./));
  });

  it('drops the read of the names of a query the person left meanwhile (WM-11b)', async () => {
    const { t } = await world();
    const held: (() => void)[] = [];
    t.client.on(
      `GET /v1/scopes/${t.org}/events`,
      () =>
        new Promise((resolve) => {
          held.push(() => resolve({ events: [], next_before: null }));
        }),
    );
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('urgency = high');
    expect(screen.getByTestId('work.search.status')).toHaveTextContent('Searching …');
    await waitFor(() => expect(held.length).toBeGreaterThan(0));
    type('login form');
    // every read of the names answers only after the person left the query
    for (let round = 0; round < 5; round += 1) {
      await act(async () => {
        while (held.length > 0) held.shift()!();
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "login form"']);
  });

  it('keeps the query texts of both languages complete, the German without sharp s (WM-11b)', () => {
    for (const key of ['search.placeholder', 'search.query', 'search.query-refused', 'search.query-unread']) {
      expect(navEn[key as keyof typeof navEn], key).toBeTruthy();
      expect(navDe[key as keyof typeof navDe], key).toBeTruthy();
      expect(navDe[key as keyof typeof navDe], key).not.toContain('ß');
    }
    expect(navDe['search.query-refused']).toBe('Das ist keine Abfrage: {problem}.');
  });

  it("searches a key as a title for a reader who cannot open the organization's names (invariant 16)", async () => {
    const { t } = await world();
    withoutOrgKey(t);
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('SEC-21');
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "SEC-21"']);
    expect(t.client.calls.filter((call) => call.target.includes('/keys/'))).toEqual([]);
  });

  it("asks the hub no count of a number for a reader without the organization's scope, and says so calmly", async () => {
    const { t } = await world();
    // a support person of a released workgroup: no principal of the organization's log
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    mount(t, `/o/${t.org}/x`, <SearchBox org={t.org} />);
    type('#5');
    await waitFor(() =>
      expect(screen.getByTestId('work.search.status')).toHaveTextContent(
        'Looking up a task by its number is open to the members of the organization.',
      ),
    );
    expect(options().map((item) => item.textContent)).toEqual(['Search the titles of all tasks for "#5"']);
    // a row it read already is still found by its number
    type('#21');
    await waitFor(() => expect(options()[0]).toHaveTextContent('Open'));
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)).toHaveLength(0);
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(0);
  });

  it('opens the search in the dialog below sm and closes it after the jump', async () => {
    const { t } = await world();
    const router = mount(t, `/o/${t.org}/x`, <WorkActions />, true);
    const opener = await screen.findByTestId('work.search.open');
    opener.focus();
    fireEvent.click(opener);
    const dialog = screen.getByTestId('work.search.dialog');
    const inside = within(dialog).getByTestId('work.search.field');
    expect(inside).toHaveFocus();
    fireEvent.change(inside, { target: { value: 'invoices' } });
    fireEvent.keyDown(inside, { key: 'Enter' });
    await waitFor(() => expect(router.state.location.hash).toBe('#q=invoices'));
    expect(screen.queryByTestId('work.search.dialog')).toBeNull();
    // the focus goes back to the button that opened the dialog, never to the body
    expect(screen.getByTestId('work.search.open')).toHaveFocus();
    cleanup();
    // "Close" closes the dialog without a jump
    const again = await world();
    mount(again.t, `/o/${again.t.org}/x`);
    fireEvent.click(await screen.findByTestId('work.search.open'));
    fireEvent.click(screen.getByTestId('work.search.dialog.dismiss'));
    expect(screen.queryByTestId('work.search.dialog')).toBeNull();
  });
});

describe('"Create"', () => {
  /** The hub of a capture: `fields` answers the write of the hub fields of the captured task. */
  function capture(t: WorkWorld, fields: (id: string) => unknown = (id) => ({ task: taskRow(t, { task_id: id }) })) {
    t.client.on('POST /v1/tasks', (body) => {
      const id = (body as { task_id: string }).task_id;
      t.client.on(`PUT /v1/tasks/${id}/fields`, () => fields(id));
      return {
        task: taskRow(t, { task_id: id, wg_id: t.wg, main_session_id: null }),
        session: null,
        events: [{ id: 'm', scope_id: t.wg, scope_seq: 1 }],
      };
    });
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    t.client.on(`GET /v1/orgs/${t.org}/topics/${OTHER}/types`, () => ({
      topic: {
        listed: true,
        types: [
          { issue_type: 'bug', type_id: null, hidden: false },
          { issue_type: 'subtask', type_id: null, hidden: false },
        ],
      },
    }));
  }

  const open = async () => {
    fireEvent.click(await screen.findByTestId('work.create'));
    return screen.findByTestId('tickets.capture');
  };

  it('opens the one capture form preset with the topic of the page, writes type and parent after the capture', async () => {
    const { t } = await world();
    const fields = held<unknown>();
    capture(t, () => fields.promise);
    const router = mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    expect(screen.getByTestId('work.create.dialog')).toHaveAccessibleName('Create a task');
    expect(screen.getByTestId('tickets.capture.topic')).toHaveValue(TOPIC);
    await waitFor(() =>
      expect(
        within(screen.getByTestId('tickets.capture.type'))
          .getAllByRole('option')
          .map((item) => item.textContent),
      ).toEqual(['Epic', 'Story', 'Task', 'Bug', 'Sub-task']),
    );
    expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task ');
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    await waitFor(() => expect(screen.getAllByTestId('tickets.capture.parent.candidate')).toHaveLength(1));
    // the hub was asked for the epics of the chosen workgroup, no task left out
    const asked = new URL(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target, 'https://x');
    expect(JSON.parse(asked.searchParams.get('query')!)).toEqual({
      where: { field: 'type', op: 'in', values: ['epic'] },
    });
    fireEvent.click(screen.getByTestId('tickets.capture.parent.candidate'));
    expect(screen.getByTestId('tickets.capture.parent.name')).toHaveTextContent('SEC-21 Checkout');
    expect(screen.getByTestId('tickets.capture.parent.change')).toHaveFocus();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Pay by card' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(t.client.calls.some((call) => call.method === 'PUT')).toBe(true));
    const put = t.client.calls.find((call) => call.method === 'PUT')!;
    const created = t.client.of('POST /v1/tasks')[0]!.body as { task_id: string; topic_id: string };
    expect(created.topic_id).toBe(TOPIC);
    expect(put.target).toBe(`/v1/tasks/${created.task_id}/fields`);
    expect(put.body).toEqual({ issue_type: 'story', parent_id: E1 });
    await act(async () => fields.resolve({ task: taskRow(t, { task_id: created.task_id, issue_type: 'story' }) }));
    expect(await screen.findByTestId('work.create.done')).toHaveTextContent('The task is captured.');
    expect(screen.getByTestId('work.create.show')).toHaveFocus();
    fireEvent.click(screen.getByTestId('work.create.another'));
    expect(await screen.findByTestId('tickets.capture')).toBeInTheDocument();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
    // the focus goes to the first field of the new form, never to the body
    await waitFor(() => expect(screen.getByTestId('tickets.capture.title')).toHaveFocus());
    expect(document.activeElement).not.toBe(document.body);
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
    void router;
  });

  it('takes the start and the due date in the same write, never in an order the hub refuses (WM-22)', async () => {
    const { t } = await world();
    capture(t);
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task '));
    const start = screen.getByTestId('tickets.capture.start');
    const due = screen.getByTestId('tickets.capture.due');
    expect(start).toHaveAccessibleName('Start date');
    expect(due).toHaveAccessibleName('Due date');
    expect(start).toHaveAttribute('min', '1900-01-01');
    expect(due).toHaveAttribute('max', '2999-12-31');
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Card payments' } });
    fireEvent.change(start, { target: { value: '2027-02-01' } });
    fireEvent.change(due, { target: { value: '2027-01-01' } });
    const problem = screen.getByTestId('tickets.capture.dates.problem');
    expect(problem).toHaveTextContent('The start date must not be after the due date.');
    expect(due).toHaveAttribute('aria-describedby', problem.id);
    expect(screen.getByTestId('tickets.capture.submit')).toBeDisabled();
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(t.client.of('POST /v1/tasks')).toHaveLength(0);
    // another type keeps the dates
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'epic ' } });
    expect(screen.getByTestId('tickets.capture.start')).toHaveValue('2027-02-01');
    fireEvent.change(screen.getByTestId('tickets.capture.due'), { target: { value: '2027-02-28' } });
    expect(screen.queryByTestId('tickets.capture.dates.problem')).toBeNull();
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(t.client.calls.filter((call) => call.method === 'PUT').map((call) => call.body)).toEqual([
      { issue_type: 'epic', start_date: '2027-02-01', due_date: '2027-02-28' },
    ]);
  });

  /** The topic has a Scrum board with one planned sprint, whose ID it answers; the other topic has no board. */
  function planned(t: WorkWorld): string {
    const board = '0190f000-0000-7000-8000-00000000b0b1';
    const sprint = '0190f000-0000-7000-8000-00000000f0f1';
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({
      boards: [
        {
          board_id: board,
          topic_id: TOPIC,
          computed: false,
          mode: 'scrum',
          swimlane: 'none',
          position: 1,
          version: 1,
          archived_at: null,
          estimate_unit: 'points',
          columns: [],
          unmapped: [],
        },
      ],
      live: 1,
      archived: 0,
    }));
    t.client.on(`GET /v1/orgs/${t.org}/topics/${OTHER}/boards`, () => ({ boards: [], live: 0, archived: 0 }));
    t.client.on(`GET /v1/orgs/${t.org}/boards/${board}/sprints`, (_body, target) => {
      const state = new URLSearchParams(target.split('?')[1]).get('state');
      const sprints =
        state === 'planned'
          ? [
              {
                sprint_id: sprint,
                board_id: board,
                number: 1,
                state: 'planned',
                start_date: null,
                end_date: null,
                started_at: null,
                started_by: null,
                completed_at: null,
                completed_by: null,
                created_at: null,
                created_by: null,
                archived_at: null,
                archived_by: null,
              },
            ]
          : [];
      return { sprints, next_before: null, total: sprints.length };
    });
    return sprint;
  }

  it('writes the chosen sprint and the story points after the capture (WM-21)', async () => {
    const { t } = await world();
    capture(t);
    const sprint = planned(t);
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task '));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.sprint')).toBeEnabled());
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Card payments' } });
    fireEvent.change(screen.getByTestId('tickets.capture.sprint'), { target: { value: sprint } });
    fireEvent.change(screen.getByTestId('tickets.capture.points'), { target: { value: '5' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(t.client.calls.filter((call) => call.method === 'PUT').map((call) => call.body)).toEqual([
      { sprint_id: sprint, points: 5 },
    ]);
  });

  it('sends a sprint only of the chosen topic: another topic clears it (WM-21)', async () => {
    const { t } = await world();
    capture(t);
    const sprint = planned(t);
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task '));
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'bug ' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.sprint')).toBeEnabled());
    fireEvent.change(screen.getByTestId('tickets.capture.sprint'), { target: { value: sprint } });
    expect(screen.getByTestId('tickets.capture.sprint')).toHaveValue(sprint);
    // the sprint belongs to the topic: another topic, and back, offers the backlog again
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: OTHER } });
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.sprint')).toBeEnabled());
    expect(screen.getByTestId('tickets.capture.sprint')).toHaveValue('');
    fireEvent.change(screen.getByTestId('tickets.capture.sprint'), { target: { value: sprint } });
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: OTHER } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('bug '));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Signup mail' } });
    expect(explained('tickets.capture.info')).toContain('No agent starts until someone starts it.');
    // what the points take stands behind the (i); points that do not fit are said beside the field
    const points = screen.getByTestId('tickets.capture.points');
    expect(explained('tickets.capture.points.info')).toContain('A whole number from 0 to 999');
    expect(points).not.toHaveAttribute('aria-describedby');
    expect(screen.queryByTestId('tickets.capture.points.note')).toBeNull();
    fireEvent.change(points, { target: { value: 'x' } });
    expect(screen.getByTestId('tickets.capture.points.note')).toHaveAttribute('role', 'status');
    expect(points).toHaveAttribute('aria-describedby', screen.getByTestId('tickets.capture.points.note').id);
    fireEvent.change(points, { target: { value: '' } });
    expect(screen.queryByTestId('tickets.capture.points.note')).toBeNull();
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(t.client.of('POST /v1/tasks')[0]!.body).toMatchObject({ topic_id: OTHER });
    // the hub would refuse a sprint of another topic, and with it the type
    expect(t.client.calls.filter((call) => call.method === 'PUT').map((call) => call.body)).toEqual([
      { issue_type: 'bug' },
    ]);
  });

  it('needs a parent for a sub-task, takes its topic, and says a refusal of the hub that "Save" repairs', async () => {
    const { t } = await world();
    let refuse = true;
    capture(t, (id) => {
      if (refuse) throw new HubError('conflict', 409);
      return { task: taskRow(t, { task_id: id }) };
    });
    task(t, S1, { issue_type: 'story', number: 31, topic_id: OTHER }, 'Card form');
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [t.store.getState().tasks.tasks[S1]],
      next_before: null,
    }));
    mount(t, `/o/${t.org}/w/${t.wg}`);
    await open();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type.note')).toHaveTextContent(''));
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'subtask ' } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Validate the card' } });
    expect(screen.getByTestId('tickets.capture.parent.none')).toHaveTextContent('A sub-task needs a parent.');
    expect(screen.getByTestId('tickets.capture.submit')).toBeDisabled();
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    expect(screen.getByTestId('tickets.capture.topic')).toHaveValue(OTHER);
    expect(screen.getByTestId('tickets.capture.topic')).toBeDisabled();
    expect(screen.getByTestId('tickets.capture.topic.locked')).toHaveTextContent(
      'A sub-task takes the topic of its parent.',
    );
    // the sub-task's offer is the parent's topic's list
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${OTHER}/types`).length).toBeGreaterThan(0));
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.work-error')).toHaveTextContent(
      'the parent does not fit its type',
    );
    expect(screen.getByTestId('tickets.capture.submit')).toHaveTextContent('Save');
    expect((t.client.of('POST /v1/tasks')[0]!.body as { topic_id: string }).topic_id).toBe(OTHER);
    refuse = false;
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    const puts = t.client.calls.filter((call) => call.method === 'PUT');
    expect(puts.map((call) => call.body)).toEqual([
      { issue_type: 'subtask', parent_id: S1 },
      { issue_type: 'subtask', parent_id: S1 },
    ]);
    fireEvent.click(screen.getByTestId('work.create.close'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
  });

  it('says any other refusal, clears the parent with another workgroup or level, and writes nothing more for a Task', async () => {
    const { t } = await world();
    capture(t, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    expect(screen.getByTestId('tickets.capture.topic')).toHaveValue('');
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'epic ' } });
    expect(screen.getByTestId('tickets.capture.parent.epic')).toHaveTextContent('An epic has no parent.');
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'bug ' } });
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    expect(screen.getByTestId('tickets.capture.parent.name')).toBeInTheDocument();
    // another type of the same level keeps the parent, another level clears it
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    expect(screen.getByTestId('tickets.capture.parent.name')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'subtask ' } });
    expect(screen.queryByTestId('tickets.capture.parent.name')).toBeNull();
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'bug ' } });
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    // "Remove the parent" and "Cancel" of the picker give the focus back to its button
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.remove'));
    expect(screen.getByTestId('tickets.capture.parent.none')).toHaveTextContent('No parent');
    expect(screen.getByTestId('tickets.capture.parent.change')).toHaveFocus();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Broken link' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.work-error')).toHaveTextContent(
      'The task is captured, but its type, parent and dates were not set',
    );
    // "Cancel" keeps the captured task: the dialog shows it as done
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
  });

  it('captures a Task without a parent with no further write, and says the types that could not be read', async () => {
    const { t } = await world();
    capture(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    expect(await screen.findByTestId('tickets.capture.type.note')).toHaveTextContent(
      'The types of the topic could not be loaded',
    );
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Plain' } });
    // a type the topic's list was not read for is not captured: "Capture task" waits for "Try again"
    expect(screen.getByTestId('tickets.capture.submit')).toBeDisabled();
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await act(async () => undefined);
    expect(t.client.of('POST /v1/tasks')).toHaveLength(0);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    fireEvent.click(screen.getByTestId('tickets.capture.type.retry'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    expect(screen.queryByTestId('tickets.capture.type.retry')).toBeNull();
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(t.client.calls.filter((call) => call.method === 'PUT')).toEqual([]);
  });

  it('offers the built-in types only to a reader without the organization key, and says when nothing is writable', async () => {
    const { t } = await world();
    capture(t);
    withoutOrgKey(t);
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} open />);
    await waitFor(() =>
      expect(within(screen.getByTestId('tickets.capture.type')).getAllByRole('option')).toHaveLength(5),
    );
    expect(t.client.of(`GET /v1/orgs/${t.org}/issue-types`)).toHaveLength(0);
    cleanup();
    const ro = await world();
    // a log without a writable workgroup for the reader
    ro.t.store.update('orgs', (orgs) => {
      const entry = orgs.byId[ro.t.org]!;
      type Log = NonNullable<typeof entry.log>;
      const state = Object.create(entry.log!.state) as Log['state'];
      state.canWriteWg = () => false;
      const log = Object.create(entry.log!, { state: { value: state } }) as Log;
      return { ...orgs, byId: { ...orgs.byId, [ro.t.org]: { ...entry, log } } };
    });
    mount(ro.t, `/o/${ro.t.org}/x`);
    fireEvent.click(await screen.findByTestId('work.create'));
    expect(await screen.findByTestId('work.create.none')).toHaveTextContent('You may not capture tasks');
    fireEvent.click(screen.getByTestId('work.create.close'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
  });

  it('waits for the log of the organization, and names a parent whose title is not read yet', async () => {
    const pending = await world();
    withoutOrgKey(pending.t);
    mount(pending.t, `/o/${pending.t.org}/x`);
    fireEvent.click(await screen.findByTestId('work.create'));
    expect(await screen.findByTestId('work.create.loading')).toHaveTextContent('Loading the form');
    cleanup();
    // also while the signed-in person is not known yet
    const anonymous = await world();
    anonymous.t.store.update('me', (me) => ({ ...me, userId: null }));
    mount(anonymous.t, `/o/${anonymous.t.org}/x`);
    fireEvent.click(await screen.findByTestId('work.create'));
    expect(await screen.findByTestId('work.create.loading')).toBeInTheDocument();
    cleanup();
    // a second workgroup without a name read is named "Unnamed", after the preset first
    const two = await world();
    const second = await idOf('second');
    await two.t.world.batch(two.t.ada, [{ type: 'wg_create', wg: second, epoch: 1 }]);
    setLog(two.t.store, two.t.org, two.t.world.log!);
    mount(two.t, `/o/${two.t.org}/w/${second}`);
    fireEvent.click(await screen.findByTestId('work.create'));
    const wgs = within(await screen.findByTestId('tickets.capture.wg')).getAllByRole('option');
    expect(wgs.map((item) => [item.getAttribute('value'), item.textContent])).toEqual([
      [second, 'Unnamed workgroup'],
      [two.t.wg, 'Research'],
    ]);
    // a sub-task under a story of the preset workgroup that has no topic: the topic is none and cannot change
    const S2 = '0190f000-0000-7000-8000-00000000e0f2';
    const story = task(two.t, S2, { issue_type: 'story', number: 41, wg_id: second, topic_id: null }, 'No topic');
    two.t.client.on(`GET /v1/workgroups/${second}/tasks`, () => ({ tasks: [story], next_before: null }));
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'subtask ' } });
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    expect(screen.getByTestId('tickets.capture.parent.name')).toHaveAttribute('data-task', S2);
    expect(screen.getByTestId('tickets.capture.topic')).toHaveValue('');
    expect(screen.getByTestId('tickets.capture.topic')).toBeDisabled();
    // another workgroup: a tree lives in one workgroup, so the parent goes and the topic is free again
    fireEvent.change(screen.getByTestId('tickets.capture.wg'), { target: { value: two.t.wg } });
    expect(screen.queryByTestId('tickets.capture.parent.name')).toBeNull();
    expect(screen.getByTestId('tickets.capture.parent.none')).toHaveTextContent('A sub-task needs a parent.');
    expect(screen.getByTestId('tickets.capture.topic')).not.toBeDisabled();
    // a workgroup changed without a parent changes nothing else
    fireEvent.change(screen.getByTestId('tickets.capture.wg'), { target: { value: second } });
    expect(screen.getByTestId('tickets.capture.wg')).toHaveValue(second);
    cleanup();
    const { t } = await world();
    capture(t);
    const bare = taskRow(t, { task_id: S1, issue_type: 'epic', number: 40 }) as TaskRow;
    putTasks(t.store, [bare]);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [bare], next_before: null }));
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    expect(screen.getByTestId('tickets.capture.parent.name')).toHaveTextContent('#40 Loading title …');
  });

  it('captures one task for a double click and for a retry after a lost answer', async () => {
    const { t } = await world();
    const answer = held<unknown>();
    let posts = 0;
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      posts += 1;
      const id = (body as { task_id: string }).task_id;
      t.client.on(`PUT /v1/tasks/${id}/fields`, () => ({ task: taskRow(t, { task_id: id }) }));
      if (lose) return answer.promise;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Once' } });
    // two submits before the hub answers: one request
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(posts).toBe(1));
    // the sealing and the request of the first submit are done; no second one followed
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(posts).toBe(1);
    // the answer is lost: the retry sends the same request (the same task ID), so the hub captures one task
    await act(async () => answer.reject(new HubError('unavailable', 503)));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    lose = false;
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(2);
    expect(ids[1]).toBe(ids[0]);
  });

  it('keeps the dialog open on Escape while the capture is on its way, and closes it after', async () => {
    const { t } = await world();
    const answer = held<unknown>();
    t.client.on('POST /v1/tasks', () => answer.promise);
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Held' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    fireEvent.keyDown(screen.getByTestId('tickets.capture.title'), { key: 'Escape' });
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
    // the answer is lost: the form keeps the prepared request, so Escape still does not drop it
    await act(async () => answer.reject(new HubError('unavailable', 503)));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByTestId('tickets.capture.title'), { key: 'Escape' });
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
    // "Cancel" asks first; "Close anyway" closes, and the dialog opened again still holds the kept request
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
    await open();
    fireEvent.keyDown(screen.getByTestId('tickets.capture.title'), { key: 'Escape' });
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
    // once the person lets it go, Escape closes the dialog at once
    fireEvent.click(screen.getByTestId('work.create.fresh'));
    fireEvent.keyDown(screen.getByTestId('tickets.capture.title'), { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
  });

  it('asks before a lost answer is closed, and finishes it as the same task when Create opens again', async () => {
    const { t } = await world();
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Lost once' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    // "Cancel" says plainly that the task may be captured, with the focus on "Try again"
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.getByTestId('tickets.capture.lost.text')).toHaveTextContent(
      'The answer was lost, so the task may already be captured. "Try again" sends the same request again',
    );
    expect(screen.getByTestId('tickets.capture.lost.retry')).toHaveFocus();
    // "Try again" sends the same request (it fails once more); the question stays with its focus
    fireEvent.click(screen.getByTestId('tickets.capture.lost.retry'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    await waitFor(() =>
      expect(screen.getByTestId('tickets.capture.lost.retry')).not.toHaveAttribute('aria-disabled', 'true'),
    );
    expect(screen.getByTestId('tickets.capture.lost.retry')).toHaveFocus();
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
    // the reproduction: Create again, the same title - the dialog offers to finish the kept capture
    lose = false;
    await open();
    expect(screen.getByTestId('work.create.resume.text')).toHaveTextContent(
      'Your last capture may already have gone through',
    );
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Lost once');
    expect(screen.getByTestId('tickets.capture.topic')).toHaveValue(TOPIC);
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(3);
    expect(new Set(ids).size).toBe(1);
    // done: nothing is left to finish, "Create another" and a new dialog start blank
    fireEvent.click(screen.getByTestId('work.create.another'));
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    await open();
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
  });

  it('keeps the focus in the dialog while "Try again" of the question is on its way, fails again and succeeds', async () => {
    const { t } = await world();
    let mode: 'lose' | 'hold' | 'ok' = 'lose';
    let refuse = true;
    const pending = held<unknown>();
    t.client.on('POST /v1/tasks', (body) => {
      if (mode === 'lose') throw new HubError('unavailable', 503);
      if (mode === 'hold') return pending.promise;
      const id = (body as { task_id: string }).task_id;
      t.client.on(`PUT /v1/tasks/${id}/fields`, () => {
        if (refuse) throw new HubError('conflict', 409);
        return { task: taskRow(t, { task_id: id, issue_type: 'bug' }) };
      });
      return { task: taskRow(t, { task_id: id, wg_id: t.wg, main_session_id: null }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    const dialog = screen.getByTestId('work.create.dialog');
    const inDialog = () => {
      expect(document.activeElement).not.toBe(document.body);
      expect(dialog.contains(document.activeElement)).toBe(true);
    };
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'bug ' } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Focus kept' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    // the error line says the truth: the task may exist
    expect(await screen.findByTestId('tickets.capture.error')).toHaveTextContent(
      'The answer was lost; the task may already be captured:',
    );
    expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    const retry = screen.getByTestId('tickets.capture.lost.retry');
    expect(retry).toHaveFocus();
    // on its way: the question stays, its button keeps the focus and is only marked busy
    mode = 'hold';
    fireEvent.click(retry);
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    expect(screen.getByTestId('tickets.capture.lost.retry')).toBe(retry);
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    expect(retry).toHaveFocus();
    inDialog();
    // a press while it is on its way sends nothing, "Close anyway" does nothing
    fireEvent.click(retry);
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    expect(t.client.of('POST /v1/tasks')).toHaveLength(2);
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
    // it fails again: the question stays with the focus on "Try again"
    await act(async () => pending.reject(new HubError('unavailable', 503)));
    await waitFor(() => expect(retry).not.toHaveAttribute('aria-disabled', 'true'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'cancel');
    expect(retry).toHaveFocus();
    inDialog();
    // it succeeds, the type is refused: the question is answered, the focus on "Save"
    mode = 'ok';
    fireEvent.click(retry);
    expect(await screen.findByTestId('tickets.capture.work-error')).toBeInTheDocument();
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).toHaveFocus());
    expect(screen.getByTestId('tickets.capture.submit')).toHaveTextContent('Save');
    inDialog();
    refuse = false;
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(screen.getByTestId('work.create.show')).toHaveFocus();
    inDialog();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(3);
    expect(new Set(ids).size).toBe(1);
  });

  it('asks before a changed input follows a lost answer, in the overview form too: the old input or a new task', async () => {
    const { t } = await world();
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    const title = () => screen.getByTestId('tickets.capture.title');
    fireEvent.change(title(), { target: { value: 'Old title' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveTextContent(
      'The answer was lost; the task may already be captured:',
    );
    // a changed input is not sent as a new task unasked
    fireEvent.change(title(), { target: { value: 'New title' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    expect(screen.getByTestId('tickets.capture.lost.text')).toHaveTextContent(
      'The answer of your last capture was lost, so that task may already be captured',
    );
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    await waitFor(() => expect(screen.getByTestId('tickets.capture.lost.retry')).toHaveFocus());
    expect(screen.getByTestId('tickets.capture.lost.retry')).toHaveTextContent('Try again with the old input');
    expect(screen.getByTestId('tickets.capture.lost.close')).toHaveTextContent('Capture as a new task');
    // the old input: the same request, the form shows its input again; it is lost once more
    fireEvent.click(screen.getByTestId('tickets.capture.lost.retry'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    await waitFor(() => expect(title()).toHaveValue('Old title'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'cancel'));
    expect(screen.getByTestId('tickets.capture.lost.retry')).toHaveFocus();
    // changed again, a new task on the person's word: a new task ID
    fireEvent.change(title(), { target: { value: 'Another' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    lose = false;
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    expect(await screen.findByTestId('tickets.capture.done')).toBeInTheDocument();
    const bodies = t.client.of('POST /v1/tasks').map((call) => call.body as { task_id: string });
    expect(bodies).toHaveLength(3);
    expect(bodies[1]!.task_id).toBe(bodies[0]!.task_id);
    expect(bodies[2]!.task_id).not.toBe(bodies[0]!.task_id);
  });

  it('keeps a request in doubt after a refusal of its retry: the first try may have captured it', async () => {
    const { t } = await world();
    let answer: HubError = new HubError('unavailable', 503);
    t.client.on('POST /v1/tasks', () => {
      throw answer;
    });
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'In doubt' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    // the same request again, refused this time (a conflict: the first may have landed)
    answer = new HubError('conflict', 409);
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'conflict'));
    expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    expect(screen.getByTestId('tickets.capture.error')).toHaveTextContent('may already be captured');
    // a changed input still asks first
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Changed' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(2);
  });

  it.each([
    ['a broken connection (status 0)', 'throw'],
    ['a 200 whose body does not fit', 'malformed'],
    ['a 2xx whose signature does not verify', 'signature'],
  ] as const)(
    'keeps %s in doubt: Cancel asks, Create opened again finishes it as the same task',
    async (_name, how) => {
      const { t } = await world();
      let lose = true;
      t.client.on('POST /v1/tasks', (body) => {
        const id = (body as { task_id: string }).task_id;
        if (lose && how === 'throw') throw new HubError('unavailable', 0);
        if (lose && how === 'signature') throw new HubError('signature_invalid', 201);
        if (lose) return { task: null, session: null, events: [] };
        return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
      });
      mount(t, `/o/${t.org}/x`);
      await open();
      fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'In doubt' } });
      await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
      fireEvent.submit(screen.getByTestId('tickets.capture'));
      expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
      expect(screen.getByTestId('tickets.capture.error')).toHaveTextContent('the task may already be captured');
      fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
      expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'cancel');
      fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
      expect(screen.queryByTestId('work.create.dialog')).toBeNull();
      lose = false;
      await open();
      expect(screen.getByTestId('work.create.resume')).toBeInTheDocument();
      expect(screen.getByTestId('tickets.capture.title')).toHaveValue('In doubt');
      await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
      fireEvent.submit(screen.getByTestId('tickets.capture'));
      expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
      const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
      expect(ids).toHaveLength(2);
      expect(ids[1]).toBe(ids[0]);
    },
  );

  it('asks before a changed title follows a broken connection in the overview form', async () => {
    const { t } = await world();
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 0);
    });
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Before' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'After' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('judges a new task by its own answer: a refusal after "Capture as a new task" is no lost answer', async () => {
    const { t } = await world();
    let answer: HubError = new HubError('unavailable', 503);
    t.client.on('POST /v1/tasks', () => {
      throw answer;
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'First' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Second' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    // the new task is refused: nothing in doubt, the question answered, the focus on the form's button
    answer = new HubError('forbidden', 403);
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'forbidden'));
    expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'false');
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).toHaveFocus());
    // "Cancel" closes at once, and nothing is offered again
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
    await open();
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(2);
    expect(ids[1]).not.toBe(ids[0]);
  });

  it('says why the question cannot send yet: a sub-task without a parent, the types of a topic not read', async () => {
    const { t } = await world();
    let lose = true;
    const types = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => types.promise);
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Blocked' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    const retry = screen.getByTestId('tickets.capture.lost.retry');
    expect(screen.queryByTestId('tickets.capture.lost.blocked')).toBeNull();
    // a start after the due date, then points that are no number: each said, and the button marked
    const field = (name: string, value: string) =>
      fireEvent.change(screen.getByTestId(`tickets.capture.${name}`), { target: { value } });
    field('start', '2027-02-01');
    field('due', '2027-01-01');
    expect(screen.getByTestId('tickets.capture.lost.blocked')).toHaveTextContent('Correct the dates first');
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    field('start', '');
    field('due', '');
    field('points', 'x');
    expect(screen.getByTestId('tickets.capture.lost.blocked')).toHaveTextContent('Correct the story points first');
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    field('points', '');
    expect(screen.queryByTestId('tickets.capture.lost.blocked')).toBeNull();
    // a sub-task without a parent: said, and the button marked
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'subtask ' } });
    expect(screen.getByTestId('tickets.capture.lost.blocked')).toHaveTextContent('A sub-task needs a parent');
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(retry);
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    // the types of the chosen topic on their way: said
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'task ' } });
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    expect(await screen.findByTestId('tickets.capture.lost.blocked')).toHaveTextContent(
      'The types of the topic are not read yet',
    );
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    // Enter in the form sends nothing either while the line says why
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'cancel');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    await act(async () => types.resolve({ topic: { listed: false, types: [] } }));
    await waitFor(() => expect(screen.queryByTestId('tickets.capture.lost.blocked')).toBeNull());
    expect(retry).not.toHaveAttribute('aria-disabled', 'true');
    // the changed input (another topic) asks; "Capture as a new task" waits for a parent as well
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    expect(screen.getByTestId('tickets.capture.lost.close')).not.toHaveAttribute('aria-disabled', 'true');
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'subtask ' } });
    expect(screen.getByTestId('tickets.capture.lost.close')).toHaveAttribute('aria-disabled', 'true');
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'task ' } });
    lose = false;
    fireEvent.click(retry);
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(2);
    expect(ids[1]).toBe(ids[0]);
  });

  it('leaves the question of a changed input without a send: "Back to the form" and Escape', async () => {
    const { t } = await world();
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    const title = () => screen.getByTestId('tickets.capture.title');
    fireEvent.change(title(), { target: { value: 'One' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    fireEvent.change(title(), { target: { value: 'Two' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    expect(screen.getByTestId('tickets.capture.lost.back')).toHaveTextContent('Back to the form');
    // Escape in the question: back to the form, the dialog stays, the focus on the field last edited, nothing sent
    await waitFor(() => expect(screen.getByTestId('tickets.capture.lost.retry')).toHaveFocus());
    fireEvent.keyDown(screen.getByTestId('tickets.capture.lost.retry'), { key: 'Escape' });
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
    await waitFor(() => expect(title()).toHaveFocus());
    expect(title()).toHaveValue('Two');
    // the request stays in doubt: "Cancel" asks; a key other than Escape changes nothing; "Back to the form" again
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'cancel');
    fireEvent.keyDown(screen.getByTestId('tickets.capture.lost.retry'), { key: 'Enter' });
    expect(screen.getByTestId('tickets.capture.lost')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.lost.back'));
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    await waitFor(() => expect(title()).toHaveFocus());
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('keeps "Back to the form" open while the question cannot send, and puts the focus on the field edited last', async () => {
    const { t } = await world();
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'One' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Two' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    // a sub-task without its parent: the sends wait, the way back does not
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'subtask ' } });
    expect(screen.getByTestId('tickets.capture.lost.blocked')).toBeInTheDocument();
    expect(screen.getByTestId('tickets.capture.lost.retry')).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByTestId('tickets.capture.lost.close')).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByTestId('tickets.capture.lost.back')).toHaveAttribute('aria-disabled', 'false');
    fireEvent.click(screen.getByTestId('tickets.capture.lost.back'));
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveFocus());
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('ignores the way back while "Try again" is on its way, and focuses the title when no field was edited', async () => {
    const { t } = await world();
    let mode: 'lose' | 'hold' = 'lose';
    const pending = held<unknown>();
    t.client.on('POST /v1/tasks', () => {
      if (mode === 'lose') throw new HubError('unavailable', 503);
      return pending.promise;
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Kept' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    // opened again: the kept capture, no field edited yet
    await open();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    mode = 'hold';
    fireEvent.click(screen.getByTestId('tickets.capture.lost.retry'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    // while it is on its way neither the button nor Escape leaves the question
    expect(screen.getByTestId('tickets.capture.lost.back')).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(screen.getByTestId('tickets.capture.lost.back'));
    fireEvent.keyDown(screen.getByTestId('tickets.capture.lost.retry'), { key: 'Escape' });
    expect(screen.getByTestId('tickets.capture.lost')).toBeInTheDocument();
    await act(async () => pending.reject(new HubError('unavailable', 503)));
    await waitFor(() =>
      expect(screen.getByTestId('tickets.capture.lost.back')).toHaveAttribute('aria-disabled', 'false'),
    );
    fireEvent.click(screen.getByTestId('tickets.capture.lost.back'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.title')).toHaveFocus());
    expect(t.client.of('POST /v1/tasks')).toHaveLength(2);
  });

  it('focuses the title when the field edited last is gone (the closed parent search)', async () => {
    const { t } = await world();
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Story' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    // a changed title, then a story under the epic, found by typing into the parent search - the field edited last,
    // which closes once the parent is chosen (type and parent are no part of the kept request's input)
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Story 2' } });
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.change(screen.getByTestId('tickets.capture.parent.search'), { target: { value: 'Check' } });
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    expect(screen.queryByTestId('tickets.capture.parent.search')).toBeNull();
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    fireEvent.click(screen.getByTestId('tickets.capture.lost.back'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.title')).toHaveFocus());
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('leaves the question in the overview form with the switch off, without a send', async () => {
    const { t } = await world(false);
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'One' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Two' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    fireEvent.keyDown(screen.getByTestId('tickets.capture.lost.retry'), { key: 'Escape' });
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.title')).toHaveFocus());
    // still in doubt: the next submit asks again, and nothing was sent by leaving
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('says a refusal of the hub as before and takes a changed input as a new task without a question', async () => {
    const { t } = await world();
    let refuse = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (refuse) throw new HubError('forbidden', 403);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Refused' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'false');
    expect(screen.getByTestId('tickets.capture.error')).not.toHaveTextContent('may already be captured');
    // a changed input goes as a new request without a question
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Changed' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.cancel')).not.toBeDisabled());
    // "Cancel" closes at once, and nothing is kept for the next dialog
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
    await open();
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
    refuse = false;
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Accepted' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(3);
    expect(new Set(ids).size).toBe(3);
  });

  it('lets a kept capture go on "Start a new task", which then sends a new request', async () => {
    const { t } = await world();
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'First' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    await open();
    fireEvent.click(screen.getByTestId('work.create.fresh'));
    // a blank form, its first field focused, the words gone
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
    await waitFor(() => expect(screen.getByTestId('tickets.capture.title')).toHaveFocus());
    lose = false;
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Second' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(2);
    expect(ids[1]).not.toBe(ids[0]);
  });

  it('finishes a kept capture with the handling the person chose, not the preselection', async () => {
    const { t } = await world();
    setConfig(t.store, { ...switched(true), features: { ...switched(true).features, task_handling: true } });
    const settings = {
      orchestrator_model: 'claude-fable-5-2',
      executor_model: 'claude-opus-5-5',
      session_model: 'claude-opus-5-5',
      default_handling: 'session',
    };
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => ({
      settings,
      defaults: settings,
      stored: false,
      set_at: null,
    }));
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg, handling: 'todo' }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    // the organization preselects a session; the person chooses "To-do only"
    await waitFor(() => expect(screen.getByTestId('tickets.capture.handling.session')).toBeChecked());
    fireEvent.click(screen.getByTestId('tickets.capture.handling.todo'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Chosen' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    lose = false;
    await open();
    // the form shows the kept choice, not the preselection, and sends the same request
    await waitFor(() => expect(screen.getByTestId('tickets.capture.handling.todo')).toBeChecked());
    expect(screen.getByTestId('tickets.capture.handling.session')).not.toBeChecked();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const bodies = t.client.of('POST /v1/tasks').map((call) => call.body as { task_id: string; handling?: string });
    expect(bodies).toHaveLength(2);
    expect(bodies[1]!.task_id).toBe(bodies[0]!.task_id);
    expect(bodies.map((body) => body.handling)).toEqual(['todo', 'todo']);
    // no session was started: no device step ran
    expect(t.client.of(`GET /v1/workgroups/${t.wg}`)).toHaveLength(0);
  });

  it('captures a new task on "Capture as a new task" also when the input was put back to the old one', async () => {
    const { t } = await world();
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    const title = () => screen.getByTestId('tickets.capture.title');
    fireEvent.change(title(), { target: { value: 'One' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.change(title(), { target: { value: 'Two' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    // the input put back while the question is open: the button still does what it says
    fireEvent.change(title(), { target: { value: 'One' } });
    lose = false;
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(2);
    expect(ids[1]).not.toBe(ids[0]);
  });

  it('shows the old type and parent with "Try again with the old input" and writes them', async () => {
    const { t } = await world();
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      const id = (body as { task_id: string }).task_id;
      if (lose) throw new HubError('unavailable', 503);
      t.client.on(`PUT /v1/tasks/${id}/fields`, () => ({ task: taskRow(t, { task_id: id, issue_type: 'story' }) }));
      return { task: taskRow(t, { task_id: id, wg_id: t.wg, main_session_id: null }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    // a story under the epic, lost
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Story' } });
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    // another title and another type; the old input brings the story under the epic back
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Bug' } });
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'bug ' } });
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    // lost once more: the form shows the old title, type and parent
    fireEvent.click(screen.getByTestId('tickets.capture.lost.retry'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('story '));
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Story');
    expect(screen.getByTestId('tickets.capture.parent.name')).toHaveTextContent('SEC-21 Checkout');
    await waitFor(() =>
      expect(screen.getByTestId('tickets.capture.lost.retry')).not.toHaveAttribute('aria-disabled', 'true'),
    );
    lose = false;
    fireEvent.click(screen.getByTestId('tickets.capture.lost.retry'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const posts = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(posts).toHaveLength(3);
    expect(new Set(posts).size).toBe(1);
    const put = t.client.calls.find((call) => call.method === 'PUT')!;
    expect(put.body).toEqual({ issue_type: 'story', parent_id: E1 });
  });

  it('offers a finished capture never again: closed after it is captured, Create opens a blank form', async () => {
    const { t } = await world();
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Finished' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    // the same request again, answered this time: the task is captured
    lose = false;
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    // "Close", not "Create another": the next dialog starts blank and offers nothing to finish
    fireEvent.click(screen.getByTestId('work.create.close'));
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
    await open();
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
    expect(t.client.of('POST /v1/tasks')).toHaveLength(2);
  });

  it('opens nothing by itself when the person comes back to an organization', async () => {
    const { t } = await world();
    mount(t, `/o/${t.org}/x`);
    await open();
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
    // another organization: the dialog goes; back again: it stays closed until "Create" is pressed
    const elsewhere = await idOf('another organization');
    act(() => setActiveOrg(t.store, elsewhere));
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    act(() => setActiveOrg(t.store, t.org));
    await screen.findByTestId('work.create');
    expect(screen.queryByTestId('work.create.dialog')).toBeNull();
    await open();
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
  });

  it('keeps a lost capture per organization: never offered in another, kept across a visit there', async () => {
    const { t } = await world();
    // a second organization the member founded, with its own workgroup
    const other = new World(await idOf('second org'), await idOf('second wg'));
    other.add(t.me);
    await other.batch(t.me, [
      { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: other.defaultWg, private: true },
    ]);
    ensureOrg(t.store, other.org);
    setLog(t.store, other.org, other.log!);
    addKeys(t.store, other.org, other.held.get(t.me.id)!);
    for (const scope of [other.org, other.defaultWg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
    t.client.on(`GET /v1/orgs/${other.org}/issue-types`, () => ({ types: [] }));
    let lose = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (lose) throw new HubError('unavailable', 503);
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Kept here' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    // in the other organization the form starts blank, and going back closes its dialog
    act(() => setActiveOrg(t.store, other.org));
    await open();
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
    act(() => setActiveOrg(t.store, t.org));
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    // back home the kept capture is offered and finished as the same task
    lose = false;
    await open();
    expect(screen.getByTestId('work.create.resume')).toBeInTheDocument();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Kept here');
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids).toHaveLength(2);
    expect(ids[1]).toBe(ids[0]);
  });

  /** A second organization the member founded, with its own workgroup, readable in the world of `t`. */
  async function secondOrg(t: WorkWorld): Promise<string> {
    const other = new World(await idOf('second org'), await idOf('second wg'));
    other.add(t.me);
    await other.batch(t.me, [
      { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: other.defaultWg, private: true },
    ]);
    ensureOrg(t.store, other.org);
    setLog(t.store, other.org, other.log!);
    addKeys(t.store, other.org, other.held.get(t.me.id)!);
    for (const scope of [other.org, other.defaultWg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
    t.client.on(`GET /v1/orgs/${other.org}/issue-types`, () => ({ types: [] }));
    return other.org;
  }

  /** Types `title` into the open form and submits it; the first `POST /v1/tasks` waits for `answer`. */
  async function submitHeld(t: WorkWorld, title: string) {
    const answer = held<unknown>();
    let first = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (first) {
        first = false;
        return answer.promise;
      }
      const id = (body as { task_id: string }).task_id;
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: title } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    return answer;
  }

  const ids = (t: WorkWorld) => t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);

  it('keeps a capture whose answer is lost after the organization changed while it was on its way', async () => {
    const { t } = await world();
    const other = await secondOrg(t);
    mount(t, `/o/${t.org}/x`);
    await open();
    const answer = await submitHeld(t, 'On its way');
    // another organization while the request is on its way (Back or Forward does the same): the dialog goes
    act(() => setActiveOrg(t.store, other));
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    // the answer is lost then: the task may be captured
    await act(async () => answer.reject(new HubError('unavailable', 503)));
    act(() => setActiveOrg(t.store, t.org));
    await open();
    // back home the capture is offered and finished as the same task, never as a second one
    expect(screen.getByTestId('work.create.resume')).toBeInTheDocument();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('On its way');
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(ids(t)).toHaveLength(2);
    expect(ids(t)[1]).toBe(ids(t)[0]);
  });

  it('offers nothing when a capture lands or is refused after the organization changed while it was on its way', async () => {
    for (const outcome of ['captured', 'refused'] as const) {
      const { t } = await world();
      const other = await secondOrg(t);
      mount(t, `/o/${t.org}/x`);
      await open();
      const answer = await submitHeld(t, 'Landed');
      act(() => setActiveOrg(t.store, other));
      await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
      const id = ids(t)[0]!;
      await act(async () =>
        outcome === 'captured'
          ? answer.resolve({ task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] })
          : answer.reject(new HubError('request_invalid', 400)),
      );
      act(() => setActiveOrg(t.store, t.org));
      await open();
      // captured: nothing is left to finish; refused: nothing was captured - either way a blank form
      expect(screen.queryByTestId('work.create.resume')).toBeNull();
      expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
      cleanup();
    }
  });

  it('keeps nothing of a capture on its way when the person signs out, lost or refused', async () => {
    for (const failure of [new HubError('unavailable', 503), new HubError('request_invalid', 400)]) {
      const { t } = await world();
      mount(t, `/o/${t.org}/x`);
      await open();
      const answer = await submitHeld(t, 'Signed out');
      // the sign-out ends the header with its kept captures
      act(() => setActiveOrg(t.store, null));
      await waitFor(() => expect(screen.queryByTestId('work.header')).toBeNull());
      await act(async () => answer.reject(failure));
      act(() => setActiveOrg(t.store, t.org));
      await open();
      expect(screen.queryByTestId('work.create.resume')).toBeNull();
      expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
      cleanup();
    }
  });

  it('still writes the type of a capture that lands after the organization changed, and offers nothing', async () => {
    const { t } = await world();
    const other = await secondOrg(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task '));
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    const answer = await submitHeld(t, 'Typed');
    act(() => setActiveOrg(t.store, other));
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    const id = ids(t)[0]!;
    t.client.on(`PUT /v1/tasks/${id}/fields`, () => ({ task: taskRow(t, { task_id: id, issue_type: 'story' }) }));
    await act(async () =>
      answer.resolve({ task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] }),
    );
    // the type follows the capture although its form went; a refusal of it would have no form to be said in
    await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${id}/fields`)).toHaveLength(1));
    expect(t.client.of(`PUT /v1/tasks/${id}/fields`)[0]!.body).toEqual({ issue_type: 'story' });
    act(() => setActiveOrg(t.store, t.org));
    await open();
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
  });

  it('lets Escape close the dialog again after a refusal: nothing was captured', async () => {
    const { t } = await world();
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('request_invalid', 400);
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Refused' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'false');
    fireEvent.keyDown(screen.getByTestId('tickets.capture.title'), { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
  });

  // The state machine of the draft (`CaptureDraft` of CaptureForm.tsx), every transition in one table: a capture of a
  // story with a unique text value, so its submit passes every await of `submit` - the uniqueness check
  // (`GET /v1/workgroups/{wg}/tasks`), the sealing of the request (`prepareCapture`), the POST, the write of type and
  // parent (`PUT /v1/tasks/{task}/fields`) and the write of the custom values (`POST /v1/events`) - and each outcome,
  // with the dialog staying open at that await (mounted), going there and coming back after every answer (unmounted),
  // and going there and opened again before the answers (unmounted, then a new dialog mounted while it waits).
  type Outcome = 'captured' | 'refused' | 'lost' | 'type refused' | 'type lost' | 'fields refused' | 'fields lost';
  type Point =
    | 'during the uniqueness check'
    | 'during the sealing'
    | 'before the POST answers'
    | 'between the POST and the type write'
    | 'between the type write and the fields write'
    | 'after the fields write';
  type Mode = 'stays open' | 'goes' | 'goes and is opened again';
  const OUTCOMES: readonly Outcome[] = [
    'captured',
    'refused',
    'lost',
    'type refused',
    'type lost',
    'fields refused',
    'fields lost',
  ];
  /** The outcomes that reach the await `point`: a refusal or a lost answer of an earlier request ends the submit. */
  const REACH: Record<Point, readonly Outcome[]> = {
    // the form that goes before the POST sends nothing; one that stays captures
    'during the uniqueness check': ['captured'],
    'during the sealing': ['captured'],
    'before the POST answers': OUTCOMES,
    'between the POST and the type write': ['captured', 'type refused', 'type lost', 'fields refused', 'fields lost'],
    'between the type write and the fields write': ['captured', 'fields refused', 'fields lost'],
    'after the fields write': OUTCOMES,
  };
  const POINTS = Object.keys(REACH) as Point[];
  const CASES = POINTS.flatMap((point) =>
    // after the fields write every answer is in: the dialog stays until then and goes afterwards
    (point === 'after the fields write'
      ? (['stays open'] as const)
      : (['stays open', 'goes', 'goes and is opened again'] as const)
    ).flatMap((mode: Mode) => REACH[point].map((outcome) => [point, mode, outcome] as const)),
  );
  const CODE = '0190f000-0000-7000-8000-00000000c0de';
  const codeField = () =>
    within(
      screen.getAllByTestId('tickets.capture.field').find((node) => node.getAttribute('data-field') === CODE)!,
    ).getByTestId('tickets.capture.field.input');

  it.each(CASES)('%s, the dialog %s, the capture %s: Create offers what is left', async (point, mode, outcome) => {
    const { t } = await world();
    const other = await secondOrg(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    // the topic's unique text field "Code"
    putSealed(t.store, t.org, [
      sealed(t.org, 610, 'topic.fields', TOPIC, { fields: [{ id: CODE, name: 'Code', type: 'text', unique: true }] }),
    ]);
    // the sealing is the await right after the submit when no unique value is checked
    const coded = point !== 'during the sealing';
    const check = held<unknown>();
    const post = held<unknown>();
    const put = held<unknown>();
    const write = held<unknown>();
    const first = { check: true, post: true, put: true, write: true };
    /** The first call of a request waits for `answer`, every later one is answered at once. */
    const once = (key: keyof typeof first, answer: ReturnType<typeof held<unknown>>, later: () => unknown) => () => {
      if (!first[key]) return later();
      first[key] = false;
      return answer.promise;
    };
    t.client.on(
      `GET /v1/workgroups/${t.wg}/tasks`,
      once('check', check, () => ({ tasks: [], next_before: null })),
    );
    const accepted = accept(t.wg);
    t.client.on('POST /v1/events', once('write', write, accepted));
    t.client.on('POST /v1/tasks', (body) => {
      const id = (body as { task_id: string }).task_id;
      t.client.on(
        `PUT /v1/tasks/${id}/fields`,
        once('put', put, () => ({ task: taskRow(t, { task_id: id, issue_type: 'story' }) })),
      );
      return once('post', post, () => ({
        task: taskRow(t, { task_id: id, wg_id: t.wg }),
        session: null,
        events: [],
      }))();
    });
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task '));
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Table' } });
    if (coded) fireEvent.change(codeField(), { target: { value: 'C-9' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    const away = async () => {
      act(() => setActiveOrg(t.store, other));
      await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    };
    const posts = () => t.client.of('POST /v1/tasks').length;
    /** After each step the dialog shows: the focus is inside the dialog, never on the page's body. */
    const focusInside = () => {
      const shown = screen.queryByTestId('work.create.dialog');
      if (shown === null) return;
      expect(document.activeElement).not.toBe(document.body);
      expect(shown.contains(document.activeElement)).toBe(true);
    };
    /** The await point `here`, the owner's draft `state` there (null: nothing handed over yet). */
    const at = async (here: Point, state: 'sending' | 'writing' | null) => {
      if (here !== point) return;
      if (mode === 'stays open') {
        // the open form waits for the answer: nothing goes twice, and Escape does not close the dialog
        expect(screen.getByTestId('tickets.capture.submit')).toBeDisabled();
        fireEvent.keyDown(screen.getByTestId('tickets.capture.title'), { key: 'Escape' });
        expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
        expect(screen.queryByTestId('work.create.resume')).toBeNull();
        return;
      }
      await away();
      if (mode === 'goes') return;
      act(() => setActiveOrg(t.store, t.org));
      fireEvent.click(await screen.findByTestId('work.create'));
      if (state === null) {
        // nothing went out: a blank form, nothing said or offered
        expect(await screen.findByTestId('tickets.capture')).toBeInTheDocument();
        expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
        focusInside();
        return;
      }
      // opened again while the request is on its way: said calmly - no form, no retry, no "Start a new task", nothing
      // said as lost, and Escape does not close it
      expect(await screen.findByTestId('work.create.sending')).toHaveAttribute('data-state', state);
      expect(screen.getByTestId('work.create.sending')).toHaveTextContent(
        state === 'sending' ? 'Your last capture is still being sent' : 'Your last task is captured',
      );
      expect(screen.queryByTestId('tickets.capture')).toBeNull();
      expect(screen.queryByTestId('work.create.fresh')).toBeNull();
      expect(screen.queryByTestId('work.create.resume')).toBeNull();
      fireEvent.keyDown(screen.getByTestId('work.create.sending'), { key: 'Escape' });
      expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
      focusInside();
    };
    if (point === 'during the sealing') {
      // the submit runs up to its first await (the sealing) and the dialog goes in the same turn
      if (mode === 'stays open') fireEvent.submit(screen.getByTestId('tickets.capture'));
      else
        act(() => {
          fireEvent.submit(screen.getByTestId('tickets.capture'));
          setActiveOrg(t.store, other);
        });
      if (mode !== 'stays open') {
        await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
        if (mode === 'goes and is opened again') {
          act(() => setActiveOrg(t.store, t.org));
          fireEvent.click(await screen.findByTestId('work.create'));
          expect(await screen.findByTestId('tickets.capture')).toBeInTheDocument();
          expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
        }
      }
    } else {
      fireEvent.submit(screen.getByTestId('tickets.capture'));
      await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(1));
      await at('during the uniqueness check', null);
      await act(async () => check.resolve({ tasks: [], next_before: null }));
    }
    if (mode !== 'stays open' && (point === 'during the uniqueness check' || point === 'during the sealing')) {
      // the form went before the POST: nothing is sent, nothing is kept
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
      });
      expect(posts()).toBe(0);
      expect(t.client.of('POST /v1/events')).toHaveLength(0);
      if (mode === 'goes') {
        act(() => setActiveOrg(t.store, t.org));
        await open();
      }
      expect(screen.queryByTestId('work.create.resume')).toBeNull();
      expect(screen.queryByTestId('work.create.sending')).toBeNull();
      expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
      return;
    }
    await waitFor(() => expect(posts()).toBe(1));
    const id = ids(t)[0]!;
    const fieldsWrites = () => t.client.of(`PUT /v1/tasks/${id}/fields`).length;
    const valueWrites = () => t.client.of('POST /v1/events').length;
    await at('before the POST answers', 'sending');
    await act(async () =>
      outcome === 'refused'
        ? post.reject(new HubError('request_invalid', 400))
        : outcome === 'lost'
          ? post.reject(new HubError('unavailable', 503))
          : post.resolve({ task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] }),
    );
    focusInside();
    const landed = outcome !== 'refused' && outcome !== 'lost';
    if (landed) {
      // the type follows the capture also when the dialog went
      await waitFor(() => expect(fieldsWrites()).toBe(1));
      await at('between the POST and the type write', 'writing');
      await act(async () =>
        outcome === 'type refused'
          ? put.reject(new HubError('conflict', 409))
          : outcome === 'type lost'
            ? put.reject(new HubError('unavailable', 503))
            : put.resolve({ task: taskRow(t, { task_id: id, issue_type: 'story' }) }),
      );
      focusInside();
    }
    const typed = landed && outcome !== 'type refused' && outcome !== 'type lost';
    /** A captured task's title is fixed: the focus is on the first field that still waits, never on an (i) before it. */
    const focusWaits = () =>
      waitFor(() => expect(typed ? codeField() : screen.getByTestId('tickets.capture.type')).toHaveFocus());
    if (typed && coded) {
      // the custom values follow the type
      await waitFor(() => expect(valueWrites()).toBe(1));
      await at('between the type write and the fields write', 'writing');
      await act(async () =>
        outcome === 'fields refused'
          ? write.reject(new HubError('forbidden', 403))
          : outcome === 'fields lost'
            ? write.reject(new HubError('unavailable', 503))
            : write.resolve(accepted()),
      );
      focusInside();
    }
    if (mode === 'stays open') {
      // every answer came while the dialog was open: it says the outcome itself, then the dialog goes
      if (outcome === 'captured') expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
      else if (!landed)
        expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute(
          'data-lost',
          String(outcome === 'lost'),
        );
      else if (!typed) expect(await screen.findByTestId('tickets.capture.work-error')).toBeInTheDocument();
      else expect(await screen.findByTestId('tickets.capture.fields-error')).toBeInTheDocument();
      focusInside();
      if (landed && outcome !== 'captured') await focusWaits();
      await away();
    }
    // every answer of the first submit is in: a later request is answered at once
    Object.assign(first, { check: false, post: false, put: false, write: false });
    if (mode === 'goes and is opened again') {
      // the dialog opened while it was on its way follows the answer
      await waitFor(() => expect(screen.queryByTestId('work.create.sending')).toBeNull());
      await screen.findByTestId('tickets.capture');
    } else {
      act(() => setActiveOrg(t.store, t.org));
      await open();
    }
    // the dialog shows what the answer left: the focus is in it, also on a captured task whose title is fixed
    focusInside();
    if (outcome === 'captured' || outcome === 'refused') {
      // nothing is kept: a blank form; a dialog that waited for the answer says how it ended
      expect(screen.queryByTestId('work.create.resume')).toBeNull();
      expect(screen.queryByTestId('tickets.capture.captured')).toBeNull();
      expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
      if (mode === 'goes and is opened again') {
        expect(screen.getByTestId('work.create.settled')).toHaveAttribute('data-outcome', outcome);
        if (outcome === 'captured')
          expect(screen.getByTestId('work.create.settled.show')).toHaveAttribute('href', `/o/${t.org}/t/${id}`);
        else expect(screen.getByTestId('work.create.settled')).toHaveTextContent('Your last capture was refused');
      } else expect(screen.queryByTestId('work.create.settled')).toBeNull();
      expect(ids(t)).toEqual([id]);
      return;
    }
    if (outcome === 'lost') {
      // may have gone through: finished as the same task, never a second one
      expect(screen.getByTestId('work.create.resume')).toBeInTheDocument();
      expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Table');
      await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
      fireEvent.submit(screen.getByTestId('tickets.capture'));
      expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
      expect(ids(t)).toEqual([id, id]);
      return;
    }
    // the task is captured: nothing "may have gone through", but a write failed - said, and "Save" writes it again
    expect(screen.queryByTestId('work.create.resume')).toBeNull();
    expect(screen.queryByTestId('work.create.settled')).toBeNull();
    expect(screen.getByTestId('tickets.capture.captured')).toBeInTheDocument();
    await focusWaits();
    if (!typed) {
      // the words of the failed write, as the open form says them: a parent that does not fit, else not set
      expect(screen.getByTestId('tickets.capture.work-error')).toHaveTextContent(
        outcome === 'type refused'
          ? 'The task is captured, but the parent does not fit its type'
          : 'The task is captured, but its type, parent and dates were not set',
      );
      expect(screen.getByTestId('tickets.capture.work-error')).toHaveAttribute(
        'data-code',
        outcome === 'type refused' ? 'conflict' : 'unavailable',
      );
    } else
      expect(screen.getByTestId('tickets.capture.fields-error')).toHaveAttribute(
        'data-code',
        outcome === 'fields refused' ? 'forbidden' : 'unavailable',
      );
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Table');
    expect(codeField()).toHaveValue('C-9');
    expect(screen.getByTestId('tickets.capture.submit')).toHaveTextContent('Save');
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    focusInside();
    // the type only when it was not written; the values always again
    expect(fieldsWrites()).toBe(typed ? 1 : 2);
    expect(valueWrites()).toBe(typed ? 2 : 1);
    expect(ids(t)).toEqual([id]);
  });

  // A write after the capture that fails while the form is mounted, with the dialog gone in the same React commit
  // (another organization): the form's own state and effect never run, so the failed write itself hands the captured
  // task to the owner (`writeFailed`), never left `writing`.
  it.each(
    (['type', 'fields'] as const).flatMap((write) =>
      (['refused', 'lost'] as const).map((outcome) => [write, outcome] as const),
    ),
  )('the %s write %s, the dialog gone in the same turn: Create offers the captured task', async (write, outcome) => {
    const { t } = await world();
    const other = await secondOrg(t);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    putSealed(t.store, t.org, [
      sealed(t.org, 610, 'topic.fields', TOPIC, { fields: [{ id: CODE, name: 'Code', type: 'text', unique: true }] }),
    ]);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    const waiting = held<unknown>();
    let first = true;
    /** The first call of the write under test waits for `waiting`, every later one is answered at once. */
    const once = (later: () => unknown) => () => {
      if (!first) return later();
      first = false;
      return waiting.promise;
    };
    const accepted = accept(t.wg);
    t.client.on('POST /v1/events', write === 'fields' ? once(accepted) : accepted);
    t.client.on('POST /v1/tasks', (body) => {
      const id = (body as { task_id: string }).task_id;
      const typed = () => ({ task: taskRow(t, { task_id: id, issue_type: 'story' }) });
      t.client.on(`PUT /v1/tasks/${id}/fields`, write === 'type' ? once(typed) : typed);
      return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
    });
    mount(t, `/o/${t.org}/topics/${TOPIC}`);
    await open();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task '));
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Table' } });
    fireEvent.change(codeField(), { target: { value: 'C-9' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    const id = ids(t)[0]!;
    if (write === 'type') await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${id}/fields`)).toHaveLength(1));
    else await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    // the write fails while the form is mounted, and the dialog goes before React commits the form's updates
    await act(async () => {
      waiting.reject(outcome === 'refused' ? new HubError('conflict', 409) : new HubError('unavailable', 503));
      await new Promise((resolve) => setTimeout(resolve, 0));
      setActiveOrg(t.store, other);
    });
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    act(() => setActiveOrg(t.store, t.org));
    await open();
    // the captured task whose write waits, never "still being written"
    expect(screen.queryByTestId('work.create.sending')).toBeNull();
    expect(screen.getByTestId('tickets.capture.captured')).toBeInTheDocument();
    const shown = screen.getByTestId(write === 'type' ? 'tickets.capture.work-error' : 'tickets.capture.fields-error');
    expect(shown).toHaveAttribute('data-code', outcome === 'refused' ? 'conflict' : 'unavailable');
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Table');
    expect(screen.getByTestId('tickets.capture.submit')).toHaveTextContent('Save');
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    expect(t.client.of(`PUT /v1/tasks/${id}/fields`)).toHaveLength(write === 'type' ? 2 : 1);
    expect(t.client.of('POST /v1/events')).toHaveLength(write === 'type' ? 1 : 2);
    expect(ids(t)).toEqual([id]);
  });

  // The retry of a lost request is `sending` like a first send, at every point of its POST and with each outcome.
  it.each(
    (['stays open', 'goes', 'goes and is opened again'] as const).flatMap((mode) =>
      (['captured', 'refused', 'lost'] as const).map((outcome) => [mode, outcome] as const),
    ),
  )(
    'a retry in flight, the dialog %s, its answer %s: the retry is sending like a first send',
    async (mode, outcome) => {
      const { t } = await world();
      const other = await secondOrg(t);
      const retry = held<unknown>();
      let calls = 0;
      t.client.on('POST /v1/tasks', () => {
        calls += 1;
        if (calls === 1) throw new HubError('unavailable', 503);
        return retry.promise;
      });
      mount(t, `/o/${t.org}/x`);
      await open();
      fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Retried' } });
      await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
      fireEvent.submit(screen.getByTestId('tickets.capture'));
      expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
      // the same request again
      fireEvent.submit(screen.getByTestId('tickets.capture'));
      await waitFor(() => expect(ids(t)).toHaveLength(2));
      const id = ids(t)[0]!;
      expect(ids(t)[1]).toBe(id);
      const away = async () => {
        act(() => setActiveOrg(t.store, other));
        await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
      };
      if (mode !== 'stays open') await away();
      if (mode === 'goes and is opened again') {
        act(() => setActiveOrg(t.store, t.org));
        fireEvent.click(await screen.findByTestId('work.create'));
        expect(await screen.findByTestId('work.create.sending')).toHaveAttribute('data-state', 'sending');
        expect(screen.queryByTestId('work.create.fresh')).toBeNull();
      }
      await act(async () =>
        outcome === 'captured'
          ? retry.resolve({ task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] })
          : retry.reject(outcome === 'lost' ? new HubError('unavailable', 503) : new HubError('request_invalid', 400)),
      );
      if (mode === 'stays open') {
        if (outcome === 'captured') expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
        else expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
        await away();
      }
      if (mode === 'goes and is opened again') await screen.findByTestId('tickets.capture');
      else {
        act(() => setActiveOrg(t.store, t.org));
        await open();
      }
      if (outcome === 'captured') {
        expect(screen.queryByTestId('work.create.resume')).toBeNull();
        expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
      } else {
        // a refusal of the retry leaves the first try in doubt: still offered, as a lost one is
        expect(screen.getByTestId('work.create.resume')).toBeInTheDocument();
        expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Retried');
      }
      expect(ids(t)).toEqual([id, id]);
    },
  );

  // Two forms (D1): the lost request is offered, its retry goes and waits - "Start a new task" is gone and Escape does
  // not close the dialog until the retry's answer is in; a lost answer offers it again.
  it('offers no "Start a new task" while the retry of an offered lost request is on its way', async () => {
    const { t } = await world();
    const retry = held<unknown>();
    let calls = 0;
    t.client.on('POST /v1/tasks', () => {
      calls += 1;
      if (calls === 1) throw new HubError('unavailable', 503);
      return retry.promise;
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'First' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    // "Cancel", "Close anyway": the request stays with "Create"
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    fireEvent.click(await screen.findByTestId('tickets.capture.lost.close'));
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    await open();
    expect(screen.getByTestId('work.create.fresh')).toBeEnabled();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(ids(t)).toHaveLength(2));
    // the retry is on its way: no "Start a new task", and Escape does not close the dialog
    await waitFor(() => expect(screen.queryByTestId('work.create.fresh')).toBeNull());
    fireEvent.keyDown(screen.getByTestId('tickets.capture.title'), { key: 'Escape' });
    expect(screen.getByTestId('work.create.dialog')).toBeInTheDocument();
    await act(async () => retry.reject(new HubError('unavailable', 503)));
    // lost again: offered again, as the same request
    expect(await screen.findByTestId('work.create.fresh')).toBeEnabled();
    expect(ids(t)).toEqual([ids(t)[0], ids(t)[0]]);
  });

  it('takes a step of a request only into a draft of that request (keepCapture)', () => {
    const draft = (task: string, state: CaptureDraft['state']): CaptureDraft => ({
      state,
      wg: 'wg',
      values: {} as CaptureDraft['values'],
      work: {} as CaptureDraft['work'],
      custom: {},
      labels: [],
      kept: null,
      captured: { row: { task_id: task } as TaskRow, workWritten: false, workFailed: null, fieldsFailed: null },
    });
    const newer = keepCapture({}, 'o', draft('B', 'captured'));
    // a step of the older request A changes nothing of B's draft, nor of no draft at all
    expect(keepCapture(newer, 'o', null, { outcome: 'captured', task: 'A' }, 'A')).toBe(newer);
    expect(keepCapture({}, 'o', draft('A', 'captured'), undefined, 'A')).toEqual({});
    // a step of B is taken; a hand-over without a request (a request that goes, the dialog's choice) always is
    expect(keepCapture(newer, 'o', null, { outcome: 'captured', task: 'B' }, 'B')).toEqual({
      o: { draft: null, settled: { outcome: 'captured', task: 'B' } },
    });
    expect(keepCapture(newer, 'o', null)).toEqual({ o: { draft: null, settled: null } });
  });

  // A new task chosen after a lost answer ("Capture as a new task"): the new request replaces the kept one in the
  // draft the moment it goes, with the dialog staying, going, or going and opened again before its answer.
  it.each(['stays open', 'goes', 'goes and is opened again'] as const)(
    'replaces a lost request by the new task chosen when the dialog %s',
    async (mode) => {
      for (const outcome of ['captured', 'lost'] as const) {
        const { t } = await world();
        const other = await secondOrg(t);
        const second = held<unknown>();
        let calls = 0;
        t.client.on('POST /v1/tasks', (body) => {
          calls += 1;
          if (calls === 1) throw new HubError('unavailable', 503);
          if (calls === 2) return second.promise;
          const id = (body as { task_id: string }).task_id;
          return { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
        });
        mount(t, `/o/${t.org}/x`);
        await open();
        fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Old' } });
        await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
        fireEvent.submit(screen.getByTestId('tickets.capture'));
        expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
        // a changed input asks first; "Capture as a new task" sends a new request
        fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'New' } });
        fireEvent.submit(screen.getByTestId('tickets.capture'));
        expect(await screen.findByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
        fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
        await waitFor(() => expect(ids(t)).toHaveLength(2));
        expect(ids(t)[1]).not.toBe(ids(t)[0]);
        const away = async () => {
          act(() => setActiveOrg(t.store, other));
          await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
        };
        if (mode !== 'stays open') await away();
        if (mode === 'goes and is opened again') {
          act(() => setActiveOrg(t.store, t.org));
          fireEvent.click(await screen.findByTestId('work.create'));
          // the new request is on its way: the old one is no longer offered
          expect(await screen.findByTestId('work.create.sending')).toHaveAttribute('data-state', 'sending');
          expect(screen.queryByTestId('work.create.resume')).toBeNull();
        }
        const id = ids(t)[1]!;
        await act(async () =>
          outcome === 'lost'
            ? second.reject(new HubError('unavailable', 503))
            : second.resolve({ task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] }),
        );
        if (mode === 'stays open') {
          if (outcome === 'captured') expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
          else expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
          await away();
        }
        if (mode === 'goes and is opened again') await screen.findByTestId('tickets.capture');
        else {
          act(() => setActiveOrg(t.store, t.org));
          await open();
        }
        if (outcome === 'captured') {
          // the new task is captured: neither request is offered any more
          expect(screen.queryByTestId('work.create.resume')).toBeNull();
          expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
          expect(ids(t)).toHaveLength(2);
        } else {
          // the new request is the one kept: finished as its own task, the old one never sent again
          expect(screen.getByTestId('work.create.resume')).toBeInTheDocument();
          expect(screen.getByTestId('tickets.capture.title')).toHaveValue('New');
          await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
          fireEvent.submit(screen.getByTestId('tickets.capture'));
          expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
          expect(ids(t)[2]).toBe(id);
        }
        cleanup();
      }
    },
  );

  it('keeps a lost request whose retry is refused after the dialog went: the first try may have captured it', async () => {
    const { t } = await world();
    const other = await secondOrg(t);
    const retry = held<unknown>();
    let calls = 0;
    t.client.on('POST /v1/tasks', () => {
      calls += 1;
      if (calls === 1) throw new HubError('unavailable', 503);
      return retry.promise;
    });
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Retried' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'true');
    // the same request again, and the dialog goes before its answer
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    act(() => setActiveOrg(t.store, other));
    await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
    await act(async () => retry.reject(new HubError('request_invalid', 400)));
    act(() => setActiveOrg(t.store, t.org));
    await open();
    expect(screen.getByTestId('work.create.resume')).toBeInTheDocument();
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Retried');
  });

  it('says a capture still on its way as being sent, without a new task, until its answer is in', async () => {
    for (const outcome of ['lost', 'captured'] as const) {
      const { t } = await world();
      const other = await secondOrg(t);
      mount(t, `/o/${t.org}/x`);
      await open();
      const answer = await submitHeld(t, 'In flight');
      act(() => setActiveOrg(t.store, other));
      await waitFor(() => expect(screen.queryByTestId('work.create.dialog')).toBeNull());
      // back before the answer: still being sent - no form, no "Start a new task", nothing said as lost
      act(() => setActiveOrg(t.store, t.org));
      fireEvent.click(await screen.findByTestId('work.create'));
      expect(await screen.findByTestId('work.create.sending')).toHaveTextContent(
        'Your last capture is still being sent',
      );
      expect(screen.queryByTestId('tickets.capture')).toBeNull();
      expect(screen.queryByTestId('work.create.fresh')).toBeNull();
      expect(screen.queryByTestId('work.create.resume')).toBeNull();
      const id = ids(t)[0]!;
      await act(async () =>
        outcome === 'lost'
          ? answer.reject(new HubError('unavailable', 503))
          : answer.resolve({ task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] }),
      );
      expect(screen.queryByTestId('work.create.sending')).toBeNull();
      if (outcome === 'lost') {
        // its answer was lost: now it is offered, with "Start a new task"
        expect(await screen.findByTestId('work.create.resume')).toBeInTheDocument();
        expect(screen.getByTestId('work.create.fresh')).toBeInTheDocument();
        expect(screen.getByTestId('tickets.capture.title')).toHaveValue('In flight');
      } else {
        // captured: nothing is left, said so, and the form starts blank
        expect(await screen.findByTestId('work.create.settled')).toHaveTextContent('Your last capture went through');
        expect(screen.queryByTestId('work.create.resume')).toBeNull();
        expect(screen.getByTestId('tickets.capture.title')).toHaveValue('');
        // the next capture is no longer said as settled
        fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Next' } });
        await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
        fireEvent.submit(screen.getByTestId('tickets.capture'));
        expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
        fireEvent.click(screen.getByTestId('work.create.another'));
        expect(await screen.findByTestId('tickets.capture')).toBeInTheDocument();
        expect(screen.queryByTestId('work.create.settled')).toBeNull();
      }
      cleanup();
    }
  });

  it("keeps the overview's own capture form as before: Cancel with a kept request closes at once", async () => {
    const { t } = await world();
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Overview' } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('tickets.capture.error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    expect(screen.queryByTestId('tickets.capture')).toBeNull();
    // the form keeps its input and its request while it stays on the page: opened again, the same task ID goes
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.getByTestId('tickets.capture.title')).toHaveValue('Overview');
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    const ids = t.client.of('POST /v1/tasks').map((call) => (call.body as { task_id: string }).task_id);
    expect(ids[1]).toBe(ids[0]);
  });

  // The capture form without an owner (the task overview, a workgroup's list), with the switch off and on: a submit whose
  // form went - at each await of `submit` - goes on as on develop: the capture and its custom values are sent once,
  // and a refusal or a lost answer after it went changes nothing more. Only the form of the dialog of "Create" stops
  // before its POST (the table above).
  const OWNERLESS = (
    ['during the uniqueness check', 'during the sealing', 'before the POST answers', 'during the fields write'] as const
  ).flatMap((point) => ([false, true] as const).map((on) => [point, on] as const));
  it.each(OWNERLESS)('lets a form without an owner that went %s go on as before (switch on: %s)', async (point, on) => {
    const { t } = await world(on);
    const CODE = '0190f000-0000-7000-8000-00000000c0de';
    putSealed(t.store, t.org, [
      sealed(t.org, 610, 'topic.fields', TOPIC, { fields: [{ id: CODE, name: 'Code', type: 'text', unique: true }] }),
    ]);
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
    const check = held<unknown>();
    const post = held<unknown>();
    const write = held<unknown>();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () =>
      point === 'during the uniqueness check' ? check.promise : { tasks: [], next_before: null },
    );
    const accepted = accept(t.wg);
    t.client.on('POST /v1/events', () => (point === 'during the fields write' ? write.promise : accepted()));
    t.client.on('POST /v1/tasks', (body) => {
      const id = (body as { task_id: string }).task_id;
      const row = { task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] };
      return point === 'before the POST answers' ? post.promise : row;
    });
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Left behind' } });
    fireEvent.change(within(screen.getByTestId('tickets.capture.field')).getByTestId('tickets.capture.field.input'), {
      target: { value: 'C-7' },
    });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    // the page is left at the await: the form unmounts
    if (point === 'during the uniqueness check')
      await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(1));
    if (point === 'before the POST answers') await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    if (point === 'during the fields write')
      await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    cleanup();
    if (point === 'during the uniqueness check') check.resolve({ tasks: [], next_before: null });
    if (point === 'before the POST answers') {
      const id = (t.client.of('POST /v1/tasks')[0]!.body as { task_id: string }).task_id;
      post.resolve({ task: taskRow(t, { task_id: id, wg_id: t.wg }), session: null, events: [] });
    }
    if (point === 'during the fields write') write.resolve(accepted());
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    // sent once, its values once - as on develop
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it.each(
    (['refused', 'lost'] as const).flatMap((outcome) => ([false, true] as const).map((on) => [outcome, on] as const)),
  )(
    'lets a form without an owner whose capture is %s after it went send nothing more (switch on: %s)',
    async (outcome, on) => {
      const { t } = await world(on);
      const post = held<unknown>();
      t.client.on('POST /v1/tasks', () => post.promise);
      mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
      fireEvent.click(screen.getByTestId('tickets.capture.open'));
      fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Left behind' } });
      await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
      fireEvent.submit(screen.getByTestId('tickets.capture'));
      await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
      cleanup();
      post.reject(outcome === 'refused' ? new HubError('request_invalid', 400) : new HubError('unavailable', 503));
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
      expect(t.client.of('POST /v1/events')).toHaveLength(0);
    },
  );

  it('drops a type the chosen topic does not offer once its list is read, with a parent that no longer fits', async () => {
    const { t } = await world();
    capture(t);
    const THIRD = '0190f000-0000-7000-8000-00000000c0c3';
    putSealed(t.store, t.org, [sealed(t.org, 602, 'topic.profile', THIRD, { name: 'Platform' })]);
    const list = held<unknown>();
    // the topic Onboarding offers only Task and Story; Platform only Epic, read slowly
    t.client.on(`GET /v1/orgs/${t.org}/topics/${OTHER}/types`, () => ({
      topic: {
        listed: true,
        types: [
          { issue_type: 'task', type_id: null, hidden: false },
          { issue_type: 'story', type_id: null, hidden: false },
        ],
      },
    }));
    t.client.on(`GET /v1/orgs/${t.org}/topics/${THIRD}/types`, () => list.promise);
    mount(t, `/o/${t.org}/x`);
    await open();
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Mixed' } });
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'bug ' } });
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: OTHER } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('task '));
    expect(screen.getByTestId('tickets.capture.type.dropped')).toHaveTextContent(
      'This topic does not offer the type Bug: the type is now Task.',
    );
    expect(
      within(screen.getByTestId('tickets.capture.type'))
        .getAllByRole('option')
        .map((o) => o.textContent),
    ).toEqual(['Task', 'Story']);
    // a choice of the person ends the note
    fireEvent.change(screen.getByTestId('tickets.capture.type'), { target: { value: 'story ' } });
    expect(screen.queryByTestId('tickets.capture.type.dropped')).toBeNull();
    fireEvent.click(screen.getByTestId('tickets.capture.parent.change'));
    fireEvent.click(await screen.findByTestId('tickets.capture.parent.candidate'));
    expect(screen.getByTestId('tickets.capture.parent.name')).toHaveAttribute('data-task', E1);
    // another topic: nothing is captured while its list is read
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: THIRD } });
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    await act(async () => undefined);
    expect(t.client.of('POST /v1/tasks')).toHaveLength(0);
    await act(async () =>
      list.resolve({ topic: { listed: true, types: [{ issue_type: 'epic', type_id: null, hidden: false }] } }),
    );
    await waitFor(() => expect(screen.getByTestId('tickets.capture.type')).toHaveValue('epic '));
    expect(screen.getByTestId('tickets.capture.type.dropped')).toHaveTextContent(
      'This topic does not offer the type Story: the type is now Epic, and the parent was removed because it does not fit Epic.',
    );
    expect(screen.queryByTestId('tickets.capture.parent.name')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).not.toBeDisabled());
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(await screen.findByTestId('work.create.done')).toBeInTheDocument();
    // the combination sent is one the topic offers
    expect(t.client.calls.filter((call) => call.method === 'PUT').map((call) => call.body)).toEqual([
      { issue_type: 'epic' },
    ]);
  });

  it('leaves the capture form as before while work management is off', async () => {
    const { t } = await world(false);
    mount(t, `/o/${t.org}/x`, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Research'} />);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.getByTestId('tickets.capture')).toBeInTheDocument();
    expect(screen.queryByTestId('tickets.capture.work')).toBeNull();
    expect(screen.getByTestId('tickets.capture.topic')).not.toBeDisabled();
  });
});
