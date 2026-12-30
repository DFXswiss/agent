// Production logs of a workgroup in jsdom (ADR-775 section 3): the release state, the switch of the organization's
// admins, the newest ten log queries with the link to the list page of all of them, that page, which reads on by
// itself, a hub without a login, and failed loads and changes.
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { Prefs } from '../../src/core/account/prefs';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { routes } from '../../src/ui/screens/wg-settings/routes';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { emptyBrowser, mount, verified } from './chat-world';
import { readOn } from './reach';

const QUERY = {
  operation_id: '0193002d-0000-7000-8000-0000000000b7',
  attempt: 1,
  task_id: '0193002d-0000-7000-8000-000000000010',
  session_id: '0193002d-0000-7000-8000-000000000011',
  owner_id: '0193000a-0000-7000-8000-000000000001',
  triggered_by: null,
  query: '{app="api"} |= "error"',
  start: '2026-12-07T10:00:00.000Z',
  end: '2026-12-07T11:00:00.000Z',
  limit: 100,
  direction: 'backward',
  outcome: 'ok',
  entries: 3,
  started_at: '2026-12-07T11:00:00.000Z',
  finished_at: '2026-12-07T11:00:01.000Z',
};

function serveSettings(t: TaskWorld) {
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
}

const open = (t: TaskWorld) => mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
const openAll = (t: TaskWorld) => mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings/logs`);

describe('production logs of a workgroup', () => {
  it('shows the release and the queries and lets an admin switch it', async () => {
    const t = await taskWorld();
    serveSettings(t);
    let released = false;
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, (_body, target) =>
      target.includes('before=')
        ? {
            released,
            set_by: null,
            set_at: null,
            configured: true,
            queries: [{ ...QUERY, attempt: 2 }],
            next_before: null,
            total: 12,
          }
        : {
            released,
            set_by: null,
            set_at: null,
            configured: true,
            queries: [QUERY],
            next_before: 'cursor',
            total: 12,
          },
    );
    t.client.on(`PUT /v1/workgroups/${t.wg}/logs`, (body) => {
      released = (body as { enabled: boolean }).enabled;
      return { released, set_by: released ? t.me.id : null, set_at: released ? '2026-12-07T12:00:00.000Z' : null };
    });
    open(t);
    expect(await screen.findByTestId('wg-settings.logs.state')).toHaveTextContent('Not released');
    expect(screen.getAllByTestId('wg-settings.logs.query')).toHaveLength(1);
    expect(screen.getByTestId('wg-settings.logs.query')).toHaveTextContent('{app="api"} |= "error"');
    // the task by words and a link, never by its ID
    const asked = screen.getByTestId('wg-settings.logs.query.task');
    expect(asked).toHaveTextContent('Untitled task');
    expect(asked).toHaveAttribute('href', `/o/${t.org}/t/${QUERY.task_id}`);
    expect(screen.getByTestId('wg-settings.logs.query')).not.toHaveTextContent(QUERY.task_id);
    // the settings ask for ten and lead to every one with the hub's number
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/logs`)[0]!.target).toContain('limit=10');
    const all = screen.getByTestId('wg-settings.logs.newest.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/settings/logs`);
    fireEvent.click(screen.getByTestId('wg-settings.logs.toggle'));
    await waitFor(() => expect(screen.getByTestId('wg-settings.logs.state')).toHaveTextContent('Released since'));
    expect(screen.getByTestId('wg-settings.logs.state')).not.toHaveTextContent('2026-12-07T12:00:00.000Z');
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/logs`)[0]!.body).toEqual({ enabled: true });
    fireEvent.click(screen.getByTestId('wg-settings.logs.toggle'));
    await waitFor(() => expect(screen.getByTestId('wg-settings.logs.state')).toHaveTextContent('Not released'));
  });

  it('lists every query on its own page, read on as it is scrolled', async () => {
    const t = await taskWorld();
    serveSettings(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, (_body, target) => ({
      released: true,
      set_by: null,
      set_at: null,
      configured: true,
      queries: [target.includes('before=') ? { ...QUERY, attempt: 2 } : QUERY],
      next_before: target.includes('before=') ? null : 'cursor',
    }));
    openAll(t);
    expect(await screen.findAllByTestId('wg-settings.logs.query')).toHaveLength(1);
    readOn('wg-settings.logs.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.logs.query')).toHaveLength(2));
    expect(screen.queryByTestId('wg-settings.logs.all.rows.older')).toBeNull();
    expect(screen.getByTestId('wg-settings.logs.all.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/settings`);
  });

  it('has the hub search the text, filter by the outcome and turn the order round', async () => {
    const t = await taskWorld();
    serveSettings(t);
    const targets = () => t.client.of(`GET /v1/workgroups/${t.wg}/logs`).map((call) => call.target.split('?')[1]);
    const searches = () => t.client.of(`POST /v1/workgroups/${t.wg}/logs/search`);
    const released = { released: true, set_by: null, set_at: null, configured: true };
    // under a search or a filter the hub names no total; here a further page without a hit follows
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, (_body, target) => ({
      ...released,
      queries: [QUERY],
      next_before: null,
      ...(!target.includes('outcome=') && { total: 34 }),
    }));
    t.client.on(`POST /v1/workgroups/${t.wg}/logs/search`, (body) => {
      const further = 'before' in (body as object);
      return {
        ...released,
        queries: further ? [] : [{ ...QUERY, outcome: 'timeout' }],
        next_before: further ? null : 'c',
      };
    });
    // what no filter offers never reaches the hub
    mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings/logs?outcome=other&sort=size`);
    expect(await screen.findByTestId('wg-settings.logs.query')).toHaveTextContent('successful · 3 entries');
    // the number of the hub, not that of the one row read
    expect(screen.getByTestId('wg-settings.logs.all.count')).toHaveTextContent('34 entries');
    const outcome = screen.getByRole('combobox', { name: 'Outcome' }) as HTMLSelectElement;
    expect([...outcome.options].map((option) => option.textContent)).toEqual([
      'All',
      'running',
      'successful',
      'invalid query',
      'error of the log store',
      'timed out',
    ]);
    fireEvent.change(outcome, { target: { value: 'timeout' } });
    await waitFor(() => expect(targets().at(-1)).toBe('outcome=timeout&sort=newest&limit=50'));
    expect(await screen.findByTestId('wg-settings.logs.query')).toBeVisible();
    expect(screen.queryByTestId('wg-settings.logs.all.count')).toBeNull();
    fireEvent.change(screen.getByTestId('wg-settings.logs.all.sort'), { target: { value: 'oldest' } });
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search the text of the queries' }), {
      target: { value: 'error' },
    });
    const search = { outcome: 'timeout', sort: 'oldest', q: 'error', limit: 50 };
    await waitFor(() => expect(searches().map((call) => call.body)).toEqual([search]));
    expect(await screen.findByTestId('wg-settings.logs.query')).toHaveTextContent('timed out · 3 entries');
    readOn('wg-settings.logs.all.rows');
    await waitFor(() => expect(searches().map((call) => call.body)).toEqual([search, { ...search, before: 'c' }]));
    // the end of the list, and still no number: the hub named none for this search
    await waitFor(() => expect(screen.queryByTestId('wg-settings.logs.all.rows.older')).toBeNull());
    expect(screen.getByTestId('wg-settings.logs.query')).toBeVisible();
    expect(screen.queryByTestId('wg-settings.logs.all.count')).toBeNull();
    expect(targets()[0]).toBe('sort=newest&limit=50');
    // the text stands in no address
    expect(t.client.calls.filter((call) => call.target.includes('error'))).toEqual([]);
  });

  it('names the task that asked by its title', async () => {
    const t = await taskWorld();
    serveSettings(t);
    putTasks(t.store, [taskRow(t, { task_id: QUERY.task_id }) as TaskRow]);
    const title = verified(t, 'task.meta', { title: 'Look at the errors' });
    putEvents(t.store, t.wg, [{ ...title, header: { ...title.header!, task: QUERY.task_id } }]);
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({
      released: true,
      set_by: null,
      set_at: null,
      configured: true,
      queries: [QUERY],
      next_before: null,
    }));
    open(t);
    const asked = await screen.findByTestId('wg-settings.logs.query.task');
    expect(asked).toHaveTextContent('Look at the errors');
    expect(asked).toHaveAttribute('href', `/o/${t.org}/t/${QUERY.task_id}`);
  });

  it('shows a running query, a hub without a login and no switch for members', async () => {
    const t = await taskWorld({ member: true });
    serveSettings(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({
      released: true,
      set_by: t.me.id,
      set_at: '2026-12-07T09:00:00.000Z',
      configured: false,
      queries: [{ ...QUERY, outcome: null, entries: null, finished_at: null }],
    }));
    open(t);
    expect(await screen.findByTestId('wg-settings.logs.query')).toHaveTextContent('running · 0 entries');
    expect(screen.getByTestId('wg-settings.logs')).toHaveTextContent('no login at the log store');
    expect(screen.queryByTestId('wg-settings.logs.toggle')).toBeNull();
  });

  it('shows an outcome it does not know as the hub names it', async () => {
    const t = await taskWorld();
    serveSettings(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({
      released: true,
      set_by: null,
      set_at: null,
      configured: true,
      queries: [{ ...QUERY, outcome: 'rate_limited' }],
      next_before: null,
    }));
    open(t);
    expect(await screen.findByTestId('wg-settings.logs.query')).toHaveTextContent('rate_limited · 3 entries');
  });

  it('says when nothing was queried and when changing fails', async () => {
    const t = await taskWorld();
    serveSettings(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({
      released: false,
      set_by: null,
      set_at: null,
      configured: true,
      queries: [],
      next_before: null,
    }));
    t.client.on(`PUT /v1/workgroups/${t.wg}/logs`, () => {
      throw new HubError('forbidden', 403);
    });
    open(t);
    expect(await screen.findByTestId('wg-settings.logs.none')).toBeVisible();
    fireEvent.click(screen.getByTestId('wg-settings.logs.toggle'));
    expect((await screen.findByTestId('wg-settings.logs.toggle.failed')).textContent).not.toContain('forbidden');
    expect(screen.queryByTestId('wg-settings.logs.failed')).toBeNull();
  });

  it('keeps the loaded queries when an older page fails', async () => {
    const t = await taskWorld();
    serveSettings(t);
    let pages = 0;
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => {
      pages += 1;
      if (pages > 1) throw new HubError('unavailable', 503);
      return { released: true, set_by: null, set_at: null, configured: true, queries: [QUERY], next_before: 'c' };
    });
    openAll(t);
    await screen.findByTestId('wg-settings.logs.all.rows.older');
    readOn('wg-settings.logs.all.rows');
    expect(await screen.findByTestId('wg-settings.logs.failed')).toBeVisible();
    expect(screen.getAllByTestId('wg-settings.logs.query')).toHaveLength(1);
  });

  it('reads the first page once although the app answers a new task context on every read', async () => {
    // `AppSession.tasks` is a getter that builds its context on every read: a `read` that depended on it was new on
    // every render, and the list re-read its first page without end and showed no row (the volume run of
    // e2e/volume/wg-settings.spec.ts: thousands of reads, `list:wg-settings.logs not shown`)
    const t = await taskWorld();
    serveSettings(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({
      released: true,
      set_by: null,
      set_at: null,
      configured: true,
      queries: [QUERY],
      next_before: null,
    }));
    const app = appStandIn({
      store: t.store,
      get tasks() {
        return { ...t.context };
      },
      browser: emptyBrowser(t),
      prefs: new Prefs(null),
    });
    const router = createMemoryRouter(routes as never, { initialEntries: [`/o/${t.org}/w/${t.wg}/settings`] });
    render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    expect(await screen.findByTestId('wg-settings.logs.query')).toHaveTextContent('{app="api"} |= "error"');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/logs`)).toHaveLength(1);
  });

  it('says when the record cannot be loaded at all', async () => {
    const t = await taskWorld();
    serveSettings(t);
    let answer: unknown = { released: 'yes' };
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => answer);
    open(t);
    expect((await screen.findByTestId('wg-settings.logs.failed')).textContent).not.toBe('');
    expect(screen.queryByTestId('wg-settings.logs.state')).toBeNull();
    answer = { released: true, set_by: null, set_at: null, configured: true, queries: [QUERY], next_before: null };
    fireEvent.click(screen.getByTestId('wg-settings.logs.failed.retry'));
    expect(await screen.findByTestId('wg-settings.logs.query')).toBeVisible();
    expect(screen.queryByTestId('wg-settings.logs.failed')).toBeNull();
  });
});
