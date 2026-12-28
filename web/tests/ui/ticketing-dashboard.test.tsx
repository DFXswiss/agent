// U-WEB-ui-tasks (ADR-455 sections 3, 5 and 6): the dashboard's view switch "List | Table | Board", the label filter
// of the list, "Manage labels", the custom fields of the topic filter in the table, and the saved views (save as private
// or shared, apply, save, rename, share, delete; only the author's own view is changed, a shared view of someone else is
// listed and applied) – in jsdom against the core test world.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { openEvent } from '../../src/core/crypto/event';
import { createI18n } from '../../src/core/i18n';
import { epochKey, ORG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { LABEL_NAME_MAX } from '../../src/core/tasks/labels';
import { fieldColumn } from '../../src/core/tasks/table';
import { DEFAULT_SORT, NO_VIEW_FILTERS } from '../../src/core/tasks/views';
import { I18nProvider } from '../../src/ui/i18n';
import { PROVIDER_FUTURE, ROUTER_FUTURE } from '../../src/ui/router';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const A = '0190f000-0000-7000-8000-00000000000a';
const B = '0190f000-0000-7000-8000-00000000000b';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const LABEL = '0190f000-0000-7000-8000-0000000000e1';
const FIELD = '0190f000-0000-7000-8000-0000000000f1';
const SHARED = '0190f000-0000-7000-8000-0000000000d1';
const OTHER = '0190f000-0000-7000-8000-0000000000ee';

let seq = 100;
function event(t: TaskWorld, scope: string, header: Record<string, unknown>, body: unknown): EventEntry {
  seq += 1;
  return {
    org: t.org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${scope}-${seq}`, ts: '2026-11-21T12:00:00.000Z', author: t.me.id, ...header },
    body,
  };
}

/** Ada's org with two tasks, a topic with one field, a label and a view shared by another member. */
async function world() {
  const t = await taskWorld();
  t.store.update('me', (me) => ({
    ...me,
    profile: { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] },
  }));
  const rowA = taskRow(t, { task_id: A, number: 1, topic_id: TOPIC, status: 'todo', main_session_id: null }) as TaskRow;
  const rowB = taskRow(t, { task_id: B, number: 2, status: 'todo', main_session_id: null }) as TaskRow;
  putEvents(t.store, t.org, [
    event(t, t.org, { kind: 'org.profile' }, { name: 'Acme' }),
    event(t, t.org, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
    event(t, t.org, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
    event(t, t.org, { kind: 'topic.profile', ref: TOPIC }, { name: 'Security' }),
    event(t, t.org, { kind: 'topic.fields', ref: TOPIC }, { fields: [{ id: FIELD, name: 'ID', type: 'text' }] }),
    event(t, t.org, { kind: 'label.profile', ref: LABEL }, { name: 'Backend', color: 'blue' }),
    event(
      t,
      t.org,
      { kind: 'view.profile', ref: SHARED, author: OTHER },
      {
        name: 'Team table',
        shared: true,
        mode: 'table',
        filters: { ...NO_VIEW_FILTERS, topic: TOPIC, labels: [LABEL], order: 'bogus', state: 'idle' },
        columns: ['title', fieldColumn(FIELD)],
        sort: { column: 'title', direction: 'asc' },
        widths: { title: 300 },
      },
    ),
  ]);
  putEvents(t.store, t.wg, [
    event(t, t.wg, { kind: 'task.meta', task: A }, { title: 'Rotate keys' }),
    event(t, t.wg, { kind: 'task.meta', task: B }, { title: 'Audit logs' }),
    event(t, t.wg, { kind: 'task.fields', task: A }, { values: { [FIELD]: 'SEC-001' }, labels: [LABEL] }),
  ]);
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => ({
    tasks: target.includes(`topic=${TOPIC}`) ? [rowA] : [rowA, rowB],
    next_before: null,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
    by_status: { todo: 2, inProgress: 0, completed: 0 },
    by_urgency: { low: 0, normal: 2, high: 0, urgent: 0 },
    by_overview: { working: 0, waiting: 0, no_agent: 2 },
    total: 2,
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
  // the hub keeps a written view and the reader reads it back (the test context's reader only records)
  let written = 0;
  t.client.on('POST /v1/events', async (body) => {
    written += 1;
    const sealed = (body as { events: { event: { header: Record<string, unknown> } }[] }).events[0]!.event;
    putEvents(t.store, t.org, [
      { ...event(t, t.org, sealed.header, await opened(t, sealed)), scopeSeq: 500 + written },
    ]);
    return { results: [{ id: 'x', scope_id: t.org, scope_seq: 500 + written }] };
  });
  return { t };
}

/** The body of a sealed org-scope event of the user. */
async function opened(t: TaskWorld, sealed: unknown): Promise<Record<string, unknown>> {
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
}

/** The dashboard under the app's own router flags: the address changes in a transition (`v7_startTransition`). */
function mount(t: TaskWorld, search = '') {
  // the full list, with "More filters" opened by the address (`?filters=1`)
  const router = createMemoryRouter([{ path: '/o/:org/tasks/all', element: <OverviewScreen /> }], {
    initialEntries: [`/o/${t.org}/tasks/all${search === '' ? '?filters=1' : `${search}&filters=1`}`],
    future: ROUTER_FUTURE,
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} future={PROVIDER_FUTURE} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

/** The bodies of the sealed `view.profile` events the screen wrote, in order. */
async function written(t: TaskWorld): Promise<Record<string, unknown>[]> {
  const out: Record<string, unknown>[] = [];
  for (const call of t.client.of('POST /v1/events')) {
    const event = (call.body as { events: { event: { header: { kind: string } } }[] }).events[0]!.event;
    if (event.header.kind === 'view.profile') out.push(await opened(t, event));
  }
  return out;
}

const titles = () => screen.getAllByTestId('tasks.row.title').map((item) => item.textContent);

/** The saved views offered ("No saved view" first, then the buttons of the views Picker). */
const viewChoices = () =>
  [screen.getByTestId('views.none'), ...screen.queryAllByTestId('views.option')].map((node) => node.textContent);
/** Chooses the saved view `id` ("" chooses "No saved view"). */
const chooseView = (id: string) =>
  fireEvent.click(
    id === ''
      ? screen.getByTestId('views.none')
      : screen.getAllByTestId('views.option').find((node) => node.getAttribute('data-view') === id)!,
  );
/** The ID of the applied view ("" for none). */
const appliedView = () => screen.getByTestId('views.select').getAttribute('data-active');

describe('the dashboard of ADR-455', () => {
  it('filters the list by label and switches to the table with the fields of the topic filter', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Audit logs', 'Rotate keys']));
    expect(screen.getByTestId('tasks.mode.list')).toHaveAttribute('aria-pressed', 'true');
    // the label filter is a picker of every label (bounded, ADR-086): "All", then the number chosen
    expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('All');
    fireEvent.click(screen.getByTestId('tasks.filter.label'));
    const option = () =>
      screen
        .getAllByTestId('tasks.filter.label.picker.option')
        .find((node) => node.getAttribute('data-label') === LABEL)!;
    fireEvent.click(option());
    await waitFor(() => expect(titles()).toEqual(['Rotate keys']));
    expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('1 chosen');
    fireEvent.click(option());
    await waitFor(() => expect(titles()).toHaveLength(2));
    expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('All');
    fireEvent.click(screen.getByTestId('tasks.filter.label'));
    // the table without a topic filter has no field column to offer
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
    expect(screen.queryByTestId('tasks.overview.sort')).toBeNull();
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    fireEvent.click(screen.getByTestId('table.columns'));
    fireEvent.change(screen.getByTestId('table.columns.picker.search'), { target: { value: 'ID' } });
    expect(screen.queryAllByTestId('table.columns.item').some((item) => item.textContent?.startsWith('ID'))).toBe(
      false,
    );
    // the topic filter offers its fields; a hub order of the table goes into the list key
    fireEvent.change(screen.getByTestId('tickets.filter.topic'), { target: { value: TOPIC } });
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(1));
    const id = screen.getAllByTestId('table.columns.item').find((item) => item.textContent?.startsWith('ID'))!;
    fireEvent.click(within(id).getByTestId('table.columns.toggle'));
    expect(screen.getAllByTestId('table.header').map((item) => item.textContent)).toContain('ID');
    const activity = screen.getAllByTestId('table.header').find((item) => item.textContent === 'Last activity')!;
    fireEvent.click(within(activity).getByTestId('table.sort'));
    fireEvent.click(within(activity).getByTestId('table.sort'));
    await waitFor(() =>
      expect(
        t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).some((call) => call.target.includes('order=activity')),
      ).toBe(true),
    );
    // a filter of the table, then the reset of the empty list clears it too
    fireEvent.change(screen.getByTestId('table.filter.title'), { target: { value: 'nothing like it' } });
    // the title column's header is the search meanwhile: the bar shows no search field then and no chip for it (the
    // header names it), and its one "Reset" clears it as every filter set outside the bar
    await waitFor(() => expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument());
    expect(screen.queryByTestId('tasks.filter.search')).toBeNull();
    expect(screen.queryAllByTestId('tasks.filter.active').map((node) => node.dataset.key)).not.toContain('title');
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(screen.getByTestId('table.filter.title')).toHaveValue('');
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    await waitFor(() => expect(titles()).toHaveLength(2));
  });

  it('saves the board mode in a view and restores the board when that view is applied', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'status' } });
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'board');
    // the sub-page shell has one width for the list, the table and the board
    expect(screen.getByTestId('tasks.overview')).toHaveClass('w-full', 'lg:px-8');
    expect(screen.queryByTestId('tasks.group.by')).toBeNull();
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Board view' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(async () => expect(await written(t)).toHaveLength(1));
    expect((await written(t))[0]).toMatchObject({ name: 'Board view', mode: 'board', group_by: 'status' });
    chooseView('');
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'list');
    expect(screen.getByTestId('tasks.overview')).toHaveClass('w-full', 'lg:px-8');
    expect(screen.getByTestId('tasks.group.by')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getAllByTestId('views.option').some((node) => node.textContent === 'Board view')).toBe(true),
    );
    const option = screen.getAllByTestId('views.option').find((node) => node.textContent === 'Board view')!;
    fireEvent.click(option);
    await waitFor(() => expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'board'));
    expect(screen.getByTestId('tasks.board')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.group.by')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    expect(screen.getByTestId('tasks.group.by')).toHaveValue('status');
  });

  it('reads the title filter of an earlier view as the search, keeps "Only not unique" and the column names', async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000d7';
    const BOTH = '0190f000-0000-7000-8000-0000000000db';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: OWN },
        {
          name: 'Keys',
          shared: false,
          mode: 'table',
          // a view of an earlier version: the title column's filter as `title`, no `search`
          filters: { topic: TOPIC, title: 'Rot', not_unique: true },
          columns: ['title', fieldColumn(FIELD)],
          sort: { column: 'title', direction: 'asc' },
          titles: { title: 'Name', [fieldColumn(FIELD)]: 'Key' },
        },
      ),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: BOTH },
        {
          name: 'Both',
          shared: false,
          mode: 'list',
          filters: { title: 'audit', search: 'keys' },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    chooseView(OWN);
    await waitFor(() =>
      // the task state's column of the page after the title (never one of the view)
      expect(screen.getAllByTestId('table.header').map((item) => item.textContent)).toEqual(['Name', 'Status', 'Key']),
    );
    // the order is the header's arrow and `aria-sort`
    expect(screen.getAllByTestId('table.header')[0]).toHaveAttribute('aria-sort', 'ascending');
    expect(screen.getAllByTestId('table.header')[0]!.querySelector('svg')).toHaveAttribute('data-sorted', 'asc');
    // one search: the title column's header shows it, the field above is left out meanwhile
    expect(screen.getByTestId('table.filter.title')).toHaveValue('Rot');
    expect(screen.queryByTestId('tasks.filter.search')).toBeNull();
    // "Rotate keys" is the only task of the topic with its key: not "not unique" as the tool counts it, so no row
    await waitFor(() => expect(screen.getByTestId('table.empty')).toBeInTheDocument());
    expect(screen.queryAllByTestId('table.row')).toHaveLength(0);
    // saved as a copy: the search as `search`, never as `title`
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Copy' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(async () => expect(await written(t)).toHaveLength(1));
    const [copy] = await written(t);
    expect(copy).toMatchObject({
      filters: { topic: TOPIC, search: 'Rot', not_unique: true },
      titles: { title: 'Name', [fieldColumn(FIELD)]: 'Key' },
    });
    expect(copy!.filters).not.toHaveProperty('title');
    // a view with both: its `search` is the search
    chooseView(BOTH);
    await waitFor(() => expect(screen.getByTestId('tasks.filter.search')).toHaveValue('keys'));
    await waitFor(() => expect(titles()).toEqual(['Rotate keys']));
    // the search is the field of the bar: no chip names it
    expect(screen.queryAllByTestId('tasks.filter.active')).toEqual([]);
  });

  it('makes the title column the search and the GitHub columns the GitHub filters', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'o' } });
    fireEvent.change(screen.getByTestId('tickets.filter.github-org'), { target: { value: 'acme' } });
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = (column: string) =>
      screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === column)!;
    fireEvent.click(within(item('github_org')).getByTestId('table.columns.toggle'));
    fireEvent.click(within(item('github_repo')).getByTestId('table.columns.toggle'));
    // one control per job: the title column is the search, the GitHub columns the GitHub filters (their upper controls
    // are left out meanwhile)
    expect(screen.queryByTestId('tasks.filter.search')).toBeNull();
    expect(screen.queryByTestId('tickets.filter.github-org')).toBeNull();
    expect(screen.queryByTestId('tickets.filter.github-repo')).toBeNull();
    expect(screen.getByTestId('table.filter.title')).toHaveValue('o');
    expect(screen.getByTestId('table.filter.github_org')).toHaveValue('acme');
    fireEvent.change(screen.getByTestId('table.filter.github_org'), { target: { value: '' } });
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    // "o" is in both titles, "audit" only in one
    fireEvent.change(screen.getByTestId('table.filter.title'), { target: { value: 'audit' } });
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(1));
    fireEvent.change(screen.getByTestId('table.filter.github_repo'), { target: { value: 'acme/vault' } });
    // saved: the view's search and GitHub filters
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'One' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(async () => expect(await written(t)).toHaveLength(1));
    const [view] = await written(t);
    expect(view!.filters).toEqual({ search: 'audit', github_repo: 'acme/vault' });
    // back in the list: the search and GitHub filters in the upper controls, nothing named twice
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('audit');
    expect(screen.getByTestId('tickets.filter.github-repo')).toHaveValue('acme/vault');
    // the card names its own search; the repository stands behind "More filters and counts" in its field, no chip
    expect(screen.queryByTestId('tasks.filter.actives')).toBeNull();
    // the card's one "Reset" clears its search and every filter
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('');
    expect(screen.getByTestId('tickets.filter.github-repo')).toHaveValue('');
    expect(screen.queryByTestId('tasks.filter.actives')).toBeNull();
  });

  it('applies the field filters of a view in the list too and keeps a grouping that does not apply yet', async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000d8';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: OWN },
        {
          name: 'Keyed list',
          shared: false,
          mode: 'list',
          // no topic filter: the field grouping does not apply here, the field filter does
          filters: { fields: { [FIELD]: { text: 'sec-' } } },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
          group_by: fieldColumn(FIELD),
          collapsed: ['none'],
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Audit logs', 'Rotate keys']));
    chooseView(OWN);
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'list');
    await waitFor(() => expect(titles()).toEqual(['Rotate keys']));
    // named above the list by the field's own name, though no topic filter names its fields
    const entry = screen.getAllByTestId('tasks.filter.active').find((node) => node.dataset.key === fieldColumn(FIELD))!;
    expect(entry).toHaveTextContent(/^ID: “sec-”$/);
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Copy' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(async () => expect(await written(t)).toHaveLength(1));
    const [copy] = await written(t);
    expect(copy).toMatchObject({
      mode: 'list',
      filters: { fields: { [FIELD]: { text: 'sec-' } } },
      group_by: fieldColumn(FIELD),
      collapsed: ['none'],
    });
  });

  it('names an active filter for a custom field whose name is unknown', async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000de';
    const UNKNOWN_FIELD = '0190f000-0000-7000-8000-0000000000f9';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: OWN },
        {
          name: 'Unknown field filter',
          shared: false,
          mode: 'table',
          filters: { fields: { [UNKNOWN_FIELD]: { text: 'orphan' } } },
          columns: ['title'],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    chooseView(OWN);
    const column = fieldColumn(UNKNOWN_FIELD);
    await waitFor(() => expect(screen.getByTestId('tasks.filter.active')).toHaveAttribute('data-key', column));
    expect(screen.getByTestId('tasks.filter.active')).toHaveTextContent(/^Unknown field: “orphan”$/);
  });

  it('applies and clears "Only not unique" without its column and warns when its scan is incomplete', async () => {
    const { t } = await world();
    const C = '0190f000-0000-7000-8000-00000000000c';
    const rowA = taskRow(t, {
      task_id: A,
      number: 1,
      topic_id: TOPIC,
      status: 'todo',
      main_session_id: null,
    }) as TaskRow;
    const rowC = taskRow(t, {
      task_id: C,
      number: 3,
      topic_id: TOPIC,
      status: 'todo',
      main_session_id: null,
    }) as TaskRow;
    const rowB = taskRow(t, { task_id: B, number: 2, status: 'todo', main_session_id: null }) as TaskRow;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => ({
      tasks: target.includes(`topic=${TOPIC}`) ? [rowA, rowC] : [rowA, rowB],
      next_before: null,
    }));
    const UNIQUE = '0190f000-0000-7000-8000-0000000000f2';
    const TITLED = '0190f000-0000-7000-8000-0000000000d9';
    const DOUBLED = '0190f000-0000-7000-8000-0000000000da';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'topic.fields', ref: TOPIC },
        {
          fields: [{ id: UNIQUE, name: 'Key', type: 'text', unique: true }],
        },
      ),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: TITLED },
        {
          name: 'Titled list',
          shared: false,
          mode: 'list',
          filters: { title: 'audit' },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: DOUBLED },
        {
          name: 'Doubled list',
          shared: false,
          mode: 'list',
          filters: { topic: TOPIC, not_unique: true },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    putEvents(t.store, t.wg, [
      event(t, t.wg, { kind: 'task.meta', task: C }, { title: 'Rotate certificates' }),
      event(t, t.wg, { kind: 'task.fields', task: A }, { values: { [UNIQUE]: 'K-1' }, labels: [] }),
      event(t, t.wg, { kind: 'task.fields', task: C }, { values: { [UNIQUE]: ' k-1' }, labels: [] }),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Audit logs', 'Rotate keys']));
    // the title filter of a view narrows the list (contained, any case)
    chooseView(TITLED);
    await waitFor(() => expect(titles()).toEqual(['Audit logs']));
    // "Only not unique": A and C hold one key over the whole topic
    chooseView(DOUBLED);
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'list');
    await waitFor(() => expect([...titles()].sort()).toEqual(['Rotate certificates', 'Rotate keys']));
    // it never narrows unseen: named above the list with its own button to clear it
    const notUniqueEntry = () =>
      screen.queryAllByTestId('tasks.filter.active').find((node) => node.dataset.key === 'notUnique');
    expect(notUniqueEntry()).toHaveTextContent('Only not unique');
    // the table gives the same rows
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() =>
      expect(
        screen
          .getAllByTestId('table.row')
          .map((item) => item.dataset.task)
          .sort(),
      ).toEqual([A, C].sort()),
    );
    // the default columns show no unique column (no box in a header): still named above the table
    expect(notUniqueEntry()).toBeDefined();
    // a shown unique column carries the box in its header: not named twice
    fireEvent.click(screen.getByTestId('table.columns'));
    fireEvent.change(screen.getByTestId('table.columns.picker.search'), { target: { value: 'Key' } });
    const keyItem = () =>
      screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === `field:${UNIQUE}`)!;
    fireEvent.click(within(keyItem()).getByTestId('table.columns.toggle'));
    await waitFor(() => expect(screen.getByTestId('table.filter.duplicates')).toBeChecked());
    expect(notUniqueEntry()).toBeUndefined();
    fireEvent.click(within(keyItem()).getByTestId('table.columns.toggle'));
    await waitFor(() => expect(notUniqueEntry()).toBeDefined());
    // without a topic filter too: A is not unique through C, a task of its topic that is not loaded in this list
    fireEvent.change(screen.getByTestId('tickets.filter.topic'), { target: { value: '' } });
    await waitFor(() => expect(screen.getAllByTestId('table.row').map((item) => item.dataset.task)).toEqual([A]));
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    await waitFor(() => expect(titles()).toEqual(['Rotate keys']));
    // C's key changes: no task holds a value twice any more, the list is empty and says so
    act(() =>
      putEvents(t.store, t.wg, [
        event(t, t.wg, { kind: 'task.fields', task: C }, { values: { [UNIQUE]: 'K-2' }, labels: [] }),
      ]),
    );
    await waitFor(() => expect(screen.queryAllByTestId('tasks.row.title')).toHaveLength(0));
    // the filters set stand behind "More filters": the bar offers its one "Reset" for them
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    // a locked newest value leaves the topic scan incomplete: the list says that uniqueness is unknown
    act(() =>
      putEvents(t.store, t.wg, [
        { ...event(t, t.wg, { kind: 'task.fields', task: C }, null), status: 'locked', code: 'key_missing' },
      ]),
    );
    await waitFor(() => expect(screen.getByTestId('tasks.not-unique-unknown')).toBeInTheDocument());
    // no unique column is shown in the list: the active-filter chip owns the clear action
    fireEvent.click(notUniqueEntry()!);
    await waitFor(() => expect(titles()).toEqual(['Audit logs', 'Rotate keys']));
    expect(notUniqueEntry()).toBeUndefined();
    expect(screen.queryByTestId('tasks.not-unique-unknown')).toBeNull();
  });

  it('says in the list that "not unique" is unknown when not every task of the topic could be read', async () => {
    const { t } = await world();
    const rowA = taskRow(t, { task_id: A, number: 1, topic_id: TOPIC, status: 'todo', main_session_id: null });
    const rowB = taskRow(t, { task_id: B, number: 2, status: 'todo', main_session_id: null });
    // the shown list answers; the topic's own list (read by the scan) fails
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (target.includes(`topic=${TOPIC}`)) throw new HubError('unavailable', 503);
      return { tasks: [rowA, rowB], next_before: null };
    });
    const LOOSE = '0190f000-0000-7000-8000-0000000000db';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'topic.fields', ref: TOPIC },
        { fields: [{ id: '0190f000-0000-7000-8000-0000000000f2', name: 'Key', type: 'text', unique: true }] },
      ),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: LOOSE },
        {
          name: 'Doubled anywhere',
          shared: false,
          mode: 'list',
          filters: { not_unique: true },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    expect(screen.queryByTestId('tasks.not-unique-unknown')).toBeNull();
    chooseView(LOOSE);
    expect(await screen.findByTestId('tasks.not-unique-unknown')).toHaveTextContent(
      'Not every task of the topic could be read',
    );
  });

  it('manages the labels of the organization', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('tasks.labels.manage'));
    expect(screen.getByTestId('labels.dialog')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.labels.manage')).toBeNull();
    fireEvent.click(screen.getByTestId('labels.close'));
    expect(screen.queryByTestId('labels.dialog')).toBeNull();
    // the modal dialog of the screens: labelled by its title, focus inside, Escape closes it
    fireEvent.click(screen.getByTestId('tasks.labels.manage'));
    const box = screen.getByRole('dialog', { name: 'Labels' });
    expect(box).toBe(screen.getByTestId('labels.dialog'));
    expect(box).toHaveAttribute('aria-modal', 'true');
    expect(box.contains(document.activeElement)).toBe(true);
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(screen.queryByTestId('labels.dialog')).toBeNull();
  });

  it('counts a label name by code points: 50 astral characters are a name, 51 are refused', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('tasks.labels.manage'));
    // no `maxLength` (it counts UTF-16 units: 50 astral characters are 100 of them)
    expect(screen.getByTestId('labels.new.name')).not.toHaveAttribute('maxlength');
    fireEvent.change(screen.getByTestId('labels.new.name'), { target: { value: '𝔸'.repeat(LABEL_NAME_MAX + 1) } });
    fireEvent.click(screen.getByTestId('labels.new.save'));
    expect(await screen.findByTestId('labels.new.error')).toBeInTheDocument();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    const name = '𝔸'.repeat(LABEL_NAME_MAX);
    fireEvent.change(screen.getByTestId('labels.new.name'), { target: { value: name } });
    fireEvent.click(screen.getByTestId('labels.new.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    const sealed = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    expect(await opened(t, sealed)).toMatchObject({ name });
  });

  it('applies a shared view, saves it as an own one and changes only the own view', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    expect(viewChoices()).toEqual(['No saved view', 'Team table (shared with you)']);
    expect(screen.getByTestId('views.none')).toHaveAttribute('aria-pressed', 'true');
    // a view of someone else: applied, not changed
    chooseView(SHARED);
    // named once: by the line above the picker, which no longer offers it
    expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: Team table (shared with you)');
    expect(screen.queryAllByTestId('views.option')).toHaveLength(0);
    expect(screen.getByTestId('views.none')).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue(TOPIC);
    await waitFor(() =>
      expect(screen.getAllByTestId('table.header').map((item) => item.textContent)).toEqual(['Title', 'Status', 'ID']),
    );
    expect(screen.getAllByTestId('table.header')[0]).toHaveAttribute('aria-sort', 'ascending');
    expect(screen.queryByTestId('views.save')).toBeNull();
    expect(screen.queryByTestId('views.rename')).toBeNull();
    // "Save as" a private copy
    fireEvent.click(screen.getByTestId('views.save-as'));
    expect(screen.getByTestId('views.submit')).toBeDisabled();
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: '  ' } });
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'My table' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(screen.queryByTestId('views.form')).toBeNull());
    let bodies = await written(t);
    expect(bodies[0]).toMatchObject({
      name: 'My table',
      shared: false,
      mode: 'table',
      columns: ['title', fieldColumn(FIELD)],
    });
    expect((bodies[0]!.filters as Record<string, unknown>).topic).toBe(TOPIC);
    await waitFor(() => expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: My table'));
    expect(viewChoices()).toEqual(['No saved view', 'Team table (shared with you)']);
    expect(appliedView()).not.toBe('');
    // the own view: save, rename, share, make private, delete
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    fireEvent.click(screen.getByTestId('views.save'));
    await waitFor(async () => expect(await written(t)).toHaveLength(2));
    fireEvent.click(screen.getByTestId('views.rename'));
    expect(screen.getByTestId('views.name')).toHaveValue('My table');
    expect(screen.queryByTestId('views.shared')).toBeNull();
    fireEvent.click(screen.getByTestId('views.cancel'));
    fireEvent.click(screen.getByTestId('views.rename'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Our table' } });
    fireEvent.submit(screen.getByTestId('views.form'));
    await waitFor(async () => expect(await written(t)).toHaveLength(3));
    await waitFor(() => expect(screen.getByTestId('views.share')).toHaveAttribute('data-shared', 'false'));
    fireEvent.click(screen.getByTestId('views.share'));
    await waitFor(() => expect(screen.getByTestId('views.share')).toHaveAttribute('data-shared', 'true'));
    expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: Our table (shared)');
    fireEvent.click(screen.getByTestId('views.share'));
    await waitFor(() => expect(screen.getByTestId('views.share')).toHaveAttribute('data-shared', 'false'));
    bodies = await written(t);
    expect(bodies.map((body) => [body.name, body.shared, body.mode])).toEqual([
      ['My table', false, 'table'],
      ['My table', false, 'list'],
      ['Our table', false, 'list'],
      ['Our table', true, 'list'],
      ['Our table', false, 'list'],
    ]);
    fireEvent.click(screen.getByTestId('views.delete'));
    fireEvent.click(screen.getByTestId('views.delete.no'));
    fireEvent.click(screen.getByTestId('views.delete'));
    // a refused delete keeps the question and says why
    const store = t.client.routes.get('POST /v1/events')!;
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('views.delete.yes'));
    await waitFor(() => expect(screen.getByTestId('views.error')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.getByTestId('views.delete.yes')).toBeInTheDocument();
    t.client.on('POST /v1/events', store);
    fireEvent.click(screen.getByTestId('views.delete.yes'));
    await waitFor(() => expect(appliedView()).toBe(''));
    expect((await written(t)).at(-1)).toMatchObject({ name: 'Our table', deleted: true });
    expect(viewChoices()).toHaveLength(2);
    // choosing "No saved view" leaves the dashboard as it is: mode, columns and filters of the view stay, only the
    // view is no longer applied
    chooseView(SHARED);
    await waitFor(() => expect(appliedView()).toBe(SHARED));
    const headers = () => screen.getAllByTestId('table.header').map((item) => item.dataset.column);
    await waitFor(() => expect(headers()).toEqual(['title', 'work_state', fieldColumn(FIELD)]));
    // the view's topic and label filters leave task A
    const shown = () => screen.getAllByTestId('table.row').map((item) => item.dataset.task);
    await waitFor(() => expect(shown()).toEqual([A]));
    // a form opened for one view closes when another view (or none) is applied: it never acts on the wrong view
    fireEvent.click(screen.getByTestId('views.save-as'));
    expect(screen.getByTestId('views.form')).toBeInTheDocument();
    chooseView('');
    expect(screen.queryByTestId('views.form')).toBeNull();
    expect(screen.getByTestId('views.none')).toHaveAttribute('aria-pressed', 'true');
    expect(appliedView()).toBe('');
    expect(screen.queryByTestId('views.applied')).toBeNull();
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
    expect(headers()).toEqual(['title', 'work_state', fieldColumn(FIELD)]);
    expect(shown()).toEqual([A]);
  });

  it('applies a list view with a workgroup, an order and a topic no longer known, then "My tasks" in the table', async () => {
    const { t } = await world();
    const PLAIN = '0190f000-0000-7000-8000-0000000000d2';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: PLAIN, author: OTHER },
        {
          name: 'Plain list',
          shared: true,
          mode: 'list',
          filters: {
            orgs: [t.org],
            workgroups: [t.wg],
            assignee: '0190f000-0000-7000-8000-0000000000c8',
            topic: '0190f000-0000-7000-8000-0000000000c9',
          },
          columns: [],
          sort: { column: 'created', direction: 'desc' },
        },
      ),
    ]);
    // a third task, captured by another member: not the user's - the hub says so (`mine=1`), no row does
    const C = '0190f000-0000-7000-8000-00000000000c';
    const rowC = taskRow(t, { task_id: C, number: 3, status: 'todo', main_session_id: null }) as TaskRow;
    putEvents(t.store, t.wg, [event(t, t.wg, { kind: 'task.meta', task: C, author: OTHER }, { title: 'Pay rent' })]);
    const rowA = taskRow(t, { task_id: A, number: 1, topic_id: TOPIC, status: 'todo', main_session_id: null });
    const rowB = taskRow(t, { task_id: B, number: 2, status: 'todo', main_session_id: null });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => ({
      tasks: target.includes('mine=1') ? [rowA, rowB] : [rowA, rowB, rowC],
      next_before: null,
    }));
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    chooseView(PLAIN);
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'list');
    expect(screen.getByTestId('tasks.overview.sort')).toHaveValue('created');
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue(t.wg);
    // every filter of the view stands in its field, no chip; a person or a topic the page cannot name is named as
    // unknown, never by its ID
    expect(screen.queryAllByTestId('tasks.filter.active')).toEqual([]);
    expect(screen.getByTestId('tasks.filter.wg')).toHaveDisplayValue('Default');
    expect(screen.getByTestId('tickets.filter.assignee')).toHaveDisplayValue('Unknown person');
    expect(screen.getByTestId('tickets.filter.topic')).toHaveDisplayValue('Unknown topic');
    await waitFor(() =>
      expect(
        t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).some((call) => call.target.includes('order=created')),
      ).toBe(true),
    );
    // the table of a view without columns shows the default columns
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() =>
      expect(screen.getAllByTestId('table.header').map((item) => item.dataset.column)).toEqual([
        'number',
        'title',
        'work_state',
        'status',
        'urgency',
        'assignee',
        'activity',
      ]),
    );
    const shown = () => screen.getAllByTestId('table.row').map((item) => item.dataset.task);
    await waitFor(() => expect(shown()).toHaveLength(3));
    const mine = document.querySelector<HTMLInputElement>('[data-testid="tasks.filter.mine"]')!;
    fireEvent.click(mine);
    await waitFor(() => expect(mine).toBeChecked());
    // only the user's own tasks stay: the table's list is the hub's "My tasks", in the table's order
    await waitFor(() => expect(shown()).toHaveLength(2));
    expect([...shown()].sort()).toEqual([A, B]);
    const asked = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target;
    expect(new URLSearchParams(asked.split('?')[1]).get('mine')).toBe('1');
  });

  it('applies a saved view that kept "only mine" as "My tasks", and keeps a change against it in the address', async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000d4';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: OWN, author: OTHER },
        // the body an earlier version wrote: the flag `mine`, then "only my tasks" of the browser
        {
          name: 'Mine, to do',
          shared: true,
          mode: 'list',
          filters: { mine: true, status: 'todo' },
          columns: [],
          sort: DEFAULT_SORT,
        },
      ),
    ]);
    const lists = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).map((call) => {
        const asked = new URLSearchParams(call.target.split('?')[1]);
        asked.delete('limit');
        asked.sort();
        return asked.toString();
      });
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    const query = (of: ReturnType<typeof mount>) => Object.fromEntries(new URLSearchParams(of.state.location.search));
    const mine = () => document.querySelector<HTMLInputElement>('[data-testid="tasks.filter.mine"]')!;
    const choose = (value: '' | '1') => {
      if (mine().checked !== (value === '1')) fireEvent.click(mine());
    };
    chooseView(OWN);
    // the hub applies it now, with the view's status
    await waitFor(() => expect(lists().at(-1)).toBe('mine=1&order=activity&status=todo'));
    expect(mine()).toBeChecked();
    expect(within(screen.getByTestId('tasks.more-filters')).getByTestId('dashboard.count.status.todo')).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    // the view's filters stand in the address with the view
    await waitFor(() =>
      expect(query(router)).toEqual({ filters: '1', view: OWN, kept: '1', mine: '1', status: 'todo' }),
    );
    // switched off against the view: the address says so, and a reload of that address shows everyone's tasks
    choose('');
    await waitFor(() => expect(query(router)).toEqual({ filters: '1', view: OWN, kept: '1', status: 'todo' }));
    await waitFor(() => expect(lists().at(-1)).toBe('order=activity&status=todo'));
    // back on
    choose('1');
    await waitFor(() => expect(query(router).mine).toBe('1'));
    // the reload of the address the page wrote (a fresh mount at it): exactly the list that was left, "My tasks" off
    choose('');
    await waitFor(() => expect(query(router)).toEqual({ filters: '1', view: OWN, kept: '1', status: 'todo' }));
    cleanup();
    const reloaded = mount(t, `?view=${OWN}&kept=1&status=todo`);
    await waitFor(() => expect(appliedView()).toBe(OWN));
    expect(mine()).not.toBeChecked();
    expect(query(reloaded)).toEqual({ filters: '1', view: OWN, kept: '1', status: 'todo' });
    await waitFor(() => expect(lists().at(-1)).toBe('order=activity&status=todo'));
    // "No saved view" keeps what the dashboard shows (everyone's tasks) and needs no word of the address for it
    chooseView('');
    await waitFor(() => expect(query(reloaded)).toEqual({ filters: '1', status: 'todo' }));
    expect(mine()).not.toBeChecked();
    // choosing the view in the bar applies it as stored: "My tasks" is on again
    chooseView(OWN);
    await waitFor(() =>
      expect(query(reloaded)).toEqual({ filters: '1', view: OWN, kept: '1', mine: '1', status: 'todo' }),
    );
    expect(mine()).toBeChecked();
    // "No saved view" keeps what the dashboard shows: "My tasks" stays on, named by the address
    chooseView('');
    await waitFor(() => expect(query(reloaded)).toEqual({ filters: '1', mine: '1', status: 'todo' }));
    expect(mine()).toBeChecked();
    // an address of before the full list kept its state (`mine=0` against the view): the view's other filters
    // apply, "My tasks" is off, and the page writes that state into the address, which a reload restores
    cleanup();
    const asked = lists().length;
    const older = mount(t, `?view=${OWN}&mine=0`);
    await waitFor(() => expect(appliedView()).toBe(OWN));
    await waitFor(() => expect(query(older)).toEqual({ filters: '1', view: OWN, kept: '1', status: 'todo' }));
    expect(older.state.historyAction).toBe('REPLACE');
    expect(mine()).not.toBeChecked();
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    expect(screen.queryAllByTestId('tasks.filter.active')).toEqual([]);
    // the hub is asked with the view's status and without "My tasks", never without the status
    await waitFor(() => expect(lists().at(-1)).toBe('order=activity&status=todo'));
    expect(lists().slice(asked)).not.toContain('order=activity');
    expect(lists().slice(asked)).not.toContain('mine=1&order=activity&status=todo');
    cleanup();
    const again = mount(t, `?view=${OWN}&kept=1&status=todo`);
    await waitFor(() => expect(appliedView()).toBe(OWN));
    expect(query(again)).toEqual({ filters: '1', view: OWN, kept: '1', status: 'todo' });
    expect(mine()).not.toBeChecked();
    // "Reset" under the view: no filter is left, the address says so, and a reload shows the same list
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    await waitFor(() => expect(query(again)).toEqual({ filters: '1', view: OWN, kept: '1' }));
    await waitFor(() => expect(lists().at(-1)).toBe('order=activity'));
    cleanup();
    const cleared = mount(t, `?view=${OWN}&kept=1`);
    await waitFor(() => expect(appliedView()).toBe(OWN));
    expect(query(cleared)).toEqual({ filters: '1', view: OWN, kept: '1' });
    expect(screen.queryAllByTestId('tasks.filter.active')).toEqual([]);
    expect(mine()).not.toBeChecked();
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('');
    expect(lists().at(-1)).toBe('order=activity');
    // going back to the address of before the reset shows its list again
    fireEvent.change(screen.getByTestId('tickets.filter.status'), { target: { value: 'completed' } });
    await waitFor(() => expect(query(cleared).status).toBe('completed'));
    chooseView('');
    await waitFor(() => expect(query(cleared)).toEqual({ filters: '1', status: 'completed' }));
    await act(async () => cleared.navigate(-1));
    await waitFor(() => expect(query(cleared)).toEqual({ filters: '1', view: OWN, kept: '1', status: 'completed' }));
    await waitFor(() => expect(appliedView()).toBe(OWN));
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('completed');
    expect(mine()).not.toBeChecked();
  });

  it('restores the list of an address the page wrote under a view that keeps only "My tasks"', async () => {
    const { t } = await world();
    const ONLY = '0190f000-0000-7000-8000-0000000000d5';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: ONLY, author: OTHER },
        { name: 'Mine', shared: true, mode: 'list', filters: { mine: true }, columns: [], sort: DEFAULT_SORT },
      ),
    ]);
    const lists = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).map((call) => {
        const asked = new URLSearchParams(call.target.split('?')[1]);
        asked.delete('limit');
        asked.sort();
        return asked.toString();
      });
    const query = (of: ReturnType<typeof mount>) => Object.fromEntries(new URLSearchParams(of.state.location.search));
    const mine = () => document.querySelector<HTMLInputElement>('[data-testid="tasks.filter.mine"]')!;
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    chooseView(ONLY);
    await waitFor(() => expect(query(router)).toEqual({ filters: '1', view: ONLY, kept: '1', mine: '1' }));
    await waitFor(() => expect(lists().at(-1)).toBe('mine=1&order=activity'));
    // the reader removes the view's one filter by its box: the address still says that it keeps the state
    fireEvent.click(mine());
    await waitFor(() => expect(query(router)).toEqual({ filters: '1', view: ONLY, kept: '1' }));
    await waitFor(() => expect(lists().at(-1)).toBe('order=activity'));
    // a reload of that address: the view is applied, and "My tasks" stays off - the list that was left
    cleanup();
    const reloaded = mount(t, `?view=${ONLY}&kept=1`);
    await waitFor(() => expect(appliedView()).toBe(ONLY));
    expect(query(reloaded)).toEqual({ filters: '1', view: ONLY, kept: '1' });
    expect(mine()).not.toBeChecked();
    expect(screen.queryAllByTestId('tasks.filter.active')).toEqual([]);
    expect(lists().at(-1)).toBe('order=activity');
    expect(lists().slice(-2)).not.toContain('mine=1&order=activity');
    // the view alone (a link, a bookmark) is the view as stored: "My tasks" on, written into the address
    cleanup();
    const linked = mount(t, `?view=${ONLY}`);
    await waitFor(() => expect(query(linked)).toEqual({ filters: '1', view: ONLY, kept: '1', mine: '1' }));
    expect(mine()).toBeChecked();
    await waitFor(() => expect(lists().at(-1)).toBe('mine=1&order=activity'));
    // an address that names the view and "My tasks" itself without keeping the state: on, as both say
    cleanup();
    const both = mount(t, `?view=${ONLY}&mine=1`);
    await waitFor(() => expect(query(both)).toEqual({ filters: '1', view: ONLY, kept: '1', mine: '1' }));
    expect(mine()).toBeChecked();
  });

  it('writes "My tasks" into a view with "Save as" and "Save", and keeps a change after it in the address', async () => {
    const { t } = await world();
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    const asked = () => {
      const found = new URLSearchParams(router.state.location.search);
      return [found.get('view') !== null, found.get('mine')];
    };
    const mine = () => document.querySelector<HTMLInputElement>('[data-testid="tasks.filter.mine"]')!;
    const choose = (value: '' | '1') => {
      if (mine().checked !== (value === '1')) fireEvent.click(mine());
    };
    const stored = async (index: number) => ((await written(t))[index]!.filters as Record<string, unknown>).mine;
    choose('1');
    await waitFor(() => expect(asked()).toEqual([false, '1']));
    // "Save as" writes "My tasks" into the view; the dashboard stays as it is
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: Mine'));
    expect(await stored(0)).toBe(true);
    await waitFor(() => expect(asked()).toEqual([true, '1']));
    expect(mine()).toBeChecked();
    // switched off after the view was saved: the address says so (it names the filter no more)
    choose('');
    await waitFor(() => expect(asked()).toEqual([true, null]));
    expect(mine()).not.toBeChecked();
    // "Save" writes that into the view; switched on again, the address says so
    fireEvent.click(screen.getByTestId('views.save'));
    await waitFor(async () => expect(await written(t)).toHaveLength(2));
    expect(await stored(1)).toBeUndefined();
    choose('1');
    await waitFor(() => expect(asked()).toEqual([true, '1']));
    // saved once more with "My tasks": the view says it
    fireEvent.click(screen.getByTestId('views.save'));
    await waitFor(async () => expect(await written(t)).toHaveLength(3));
    expect(await stored(2)).toBe(true);
    // an address without the view and without "My tasks" shows everyone's tasks: nothing is on that it does not say
    await act(async () => {
      await router.navigate(`/o/${t.org}/tasks/all?filters=1`);
    });
    await waitFor(() => expect(mine()).not.toBeChecked());
    expect(screen.queryAllByTestId('tasks.filter.active').map((node) => node.dataset.key)).not.toContain('mine');
  });

  it('makes the workgroup column the one choice of workgroups, also for a view applied in the table', async () => {
    const { t } = await world();
    const WIDE = '0190f000-0000-7000-8000-0000000000d3';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: WIDE, author: OTHER },
        {
          name: 'Workgroup table',
          shared: true,
          mode: 'table',
          filters: { orgs: [t.org], workgroups: [t.wg] },
          columns: ['number', 'title', 'workgroup'],
          sort: { column: 'number', direction: 'asc' },
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    // a workgroup chosen above: the workgroup column's header shows it, the select above is left out meanwhile
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: t.wg } });
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = (column: string) =>
      screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === column)!;
    fireEvent.click(within(item('workgroup')).getByTestId('table.columns.toggle'));
    await waitFor(() => expect(screen.queryByTestId('tasks.filter.wg')).toBeNull());
    expect(screen.getByTestId('table.filter.workgroup')).toHaveTextContent('1 chosen');
    // cleared in the header: the one choice is cleared (the select above reads it once the column is hidden)
    fireEvent.click(screen.getByTestId('table.filter.workgroup'));
    fireEvent.click(screen.getByTestId('table.filter.workgroup.option'));
    expect(screen.getByTestId('table.filter.workgroup')).toHaveTextContent('All');
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
    // a view applied in the table: its workgroups are that one choice, shown in the column's header
    chooseView(WIDE);
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
    await waitFor(() =>
      expect(screen.getAllByTestId('table.header').map((node) => node.dataset.column)).toContain('workgroup'),
    );
    expect(screen.queryByTestId('tasks.filter.wg')).toBeNull();
    expect(screen.getByTestId('table.filter.workgroup')).toHaveTextContent('1 chosen');
    fireEvent.click(screen.getByTestId('table.filter.workgroup'));
    fireEvent.click(screen.getByTestId('table.filter.workgroup.option'));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    // saved: no workgroup chosen any more
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'All workgroups' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(async () => expect(await written(t)).toHaveLength(1));
    const [copy] = await written(t);
    expect(copy!.filters).not.toHaveProperty('workgroups');
  });

  it('says why a view could not be saved', async () => {
    const { t } = await world();
    // the organization's events cannot be pulled: the views (and topics, labels) stay as the store has them
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('views.shared'));
    // a save reads the views of the org first: while they cannot be read, nothing is saved
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(screen.getByTestId('views.error')).toHaveAttribute('data-code', 'unavailable'));
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(screen.getByTestId('views.error')).toHaveAttribute('data-code', 'forbidden'));
    expect(screen.getByTestId('views.form')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'x'.repeat(101) } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(screen.getByTestId('views.error')).toHaveAttribute('data-code', 'request_invalid'));
    expect(screen.getByTestId('views.error')).toHaveTextContent('1 to 100 characters');
    // a hub that does not know views yet
    t.client.on('POST /v1/events', () => {
      throw new HubError('kind_not_allowed', 403);
    });
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() =>
      expect(screen.getByTestId('views.error')).toHaveAttribute('data-code', 'ticketing_unsupported'),
    );
    expect(screen.getByTestId('views.error').textContent).toBe('The hub does not support this yet.');
  });

  it('shows each filter once in the table: the header of a shown column replaces the control above it', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    const above = () =>
      ['status', 'urgency', 'assignee', 'topic'].filter((name) => screen.queryByTestId(`tickets.filter.${name}`));
    expect(above()).toEqual(['status', 'urgency', 'assignee', 'topic']);
    expect(screen.getByTestId('tasks.filter.label')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    // the default columns show status, urgency and person in their headers; the topic and labels are not shown
    expect(above()).toEqual(['topic']);
    expect(screen.getByTestId('table.filter.status')).toBeInTheDocument();
    expect(screen.getByTestId('tasks.filter.label')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = (column: string) =>
      screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === column)!;
    fireEvent.click(within(item('labels')).getByTestId('table.columns.toggle'));
    fireEvent.click(within(item('topic')).getByTestId('table.columns.toggle'));
    expect(above()).toEqual([]);
    expect(screen.queryByTestId('tasks.filter.label')).toBeNull();
    // a filter set in the header filters as before
    fireEvent.change(screen.getByTestId('table.filter.topic'), { target: { value: TOPIC } });
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(1));
    // back in the list every control is there again, with the value set in the table
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    expect(above()).toEqual(['status', 'urgency', 'assignee', 'topic']);
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue(TOPIC);
  });

  it("takes a chosen view's text filter into the shown column's input, and names a filter of an unknown field", async () => {
    const { t } = await world();
    const KEYED = '0190f000-0000-7000-8000-0000000000d9';
    const GONE = '0190f000-0000-7000-8000-0000000000fe';
    const view = (ref: string, name: string, mode: string, filters: Record<string, unknown>) =>
      event(
        t,
        t.org,
        { kind: 'view.profile', ref },
        {
          name,
          shared: false,
          mode,
          filters: { ...NO_VIEW_FILTERS, topic: TOPIC, ...filters },
          columns: ['title', fieldColumn(FIELD)],
          sort: { column: 'title', direction: 'asc' },
        },
      );
    const LISTED = '0190f000-0000-7000-8000-0000000000da';
    putEvents(t.store, t.org, [
      view(KEYED, 'Keyed table', 'table', { fields: { [FIELD]: { text: 'sec-' } } }),
      // a filter of a field no topic defines any more
      view(LISTED, 'Old list', 'list', { fields: { [GONE]: { text: 'x' } } }),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    chooseView(SHARED);
    const input = () => screen.getByTestId(`table.filter.${fieldColumn(FIELD)}`);
    await waitFor(() => expect(input()).toHaveValue(''));
    fireEvent.change(input(), { target: { value: 'typed' } });
    expect(input()).toHaveValue('typed');
    // another view sets the column's filter while its input stays: the input shows the view's text, not the typed one
    chooseView(KEYED);
    await waitFor(() => expect(input()).toHaveValue('sec-'));
    // a view in the list names its filter of a field without a definition as an unknown field
    chooseView(LISTED);
    const entry = await waitFor(() =>
      screen.getAllByTestId('tasks.filter.active').find((node) => node.dataset.key === fieldColumn(GONE))!,
    );
    expect(entry).toHaveTextContent(/^Unknown field: “x”$/);
  });

  it('names a filter of a column the table does not show above it, with a button to clear it', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    // a filter in the header of a shown column is named there only
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(1));
    // no chip names it: the line holds the reset alone
    expect(screen.queryByTestId('tasks.filter.active')).toBeNull();
    expect(screen.getByTestId('tasks.filters.more.toggle')).toHaveTextContent(/^More filters and counts$/);
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    // the column hidden: its filter still applies and is named above the table
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = (column: string) =>
      screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === column)!;
    fireEvent.click(within(item('number')).getByTestId('table.columns.toggle'));
    expect(screen.getAllByTestId('table.row')).toHaveLength(1);
    expect(screen.getByTestId('tasks.filter.active')).toHaveAttribute('data-key', 'number');
    fireEvent.click(screen.getByTestId('tasks.filter.active'));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    expect(screen.queryByTestId('tasks.filter.actives')).toBeNull();
    // the title column's header is the search: hidden, the search above comes back with its text
    expect(screen.queryByTestId('tasks.filter.search')).toBeNull();
    fireEvent.change(screen.getByTestId('table.filter.title'), { target: { value: 'audit' } });
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(1));
    fireEvent.click(within(item('title')).getByTestId('table.columns.toggle'));
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('audit');
    expect(screen.queryAllByTestId('tasks.filter.active')).toEqual([]);
    expect(screen.getAllByTestId('table.row')).toHaveLength(1);
  });

  it('keeps the ranges of the number, creation and last activity and the workgroup filter in a view', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(2));
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = (column: string) =>
      screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === column)!;
    const find = (name: string) =>
      fireEvent.change(screen.getByTestId('table.columns.picker.search'), { target: { value: name } });
    find('Created');
    fireEvent.click(within(item('created')).getByTestId('table.columns.toggle'));
    find('');
    fireEvent.click(within(item('workgroup')).getByTestId('table.columns.toggle'));
    fireEvent.click(screen.getByTestId('table.columns'));
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    fireEvent.change(screen.getByTestId('table.filter.created.min'), { target: { value: '2026-11-21' } });
    fireEvent.change(screen.getByTestId('table.filter.activity.max'), { target: { value: '2026-11-30' } });
    // the workgroup column's filter is the one control of the workgroups while the column is shown (none above it)
    expect(screen.queryByTestId('tasks.filter.wg')).toBeNull();
    fireEvent.click(screen.getByTestId('table.filter.workgroup'));
    fireEvent.click(screen.getByTestId('table.filter.workgroup.option'));
    await waitFor(() => expect(screen.getAllByTestId('table.row').map((row) => row.dataset.task)).toEqual([B]));
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Ranges' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(async () => expect(await written(t)).toHaveLength(1));
    const [view] = await written(t);
    expect(view!.filters).toEqual({
      workgroups: [t.wg],
      number: { min: 2 },
      created: { from: '2026-11-21' },
      activity: { to: '2026-11-30' },
    });
    // applied again on a fresh dashboard: the same ranges, the workgroup chosen
    cleanup();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.click(screen.getAllByTestId('views.option').find((node) => node.textContent === 'Ranges')!);
    await waitFor(() => expect(screen.getAllByTestId('table.row').map((row) => row.dataset.task)).toEqual([B]));
    expect(screen.getByTestId('table.filter.number.min')).toHaveValue(2);
    expect(screen.getByTestId('table.filter.created.min')).toHaveValue('2026-11-21');
    expect(screen.getByTestId('table.filter.activity.max')).toHaveValue('2026-11-30');
    // the workgroup chosen: shown above the list (the table shows the workgroup column's filter instead)
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue(t.wg);
  });

  it("reads the own view's newest version before a change, and refuses a locked one with its text", async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000d9';
    const body = { name: 'Mine', shared: false, mode: 'list', filters: {}, columns: [], sort: DEFAULT_SORT };
    putEvents(t.store, t.org, [event(t, t.org, { kind: 'view.profile', ref: OWN }, body)]);
    let hold = false;
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/scopes/${t.org}/events`, async (_body, target) => {
      if (hold && target.includes('kinds=view.profile')) await held;
      return { events: [], next_before: null };
    });
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    hold = true;
    chooseView(OWN);
    expect(screen.getByTestId('views.loading').textContent).toBe('Reading the newest version from the hub …');
    expect(screen.getByTestId('views.save')).toBeDisabled();
    expect(screen.getByTestId('views.rename')).toBeDisabled();
    await act(async () => release());
    await waitFor(() => expect(screen.queryByTestId('views.loading')).toBeNull());
    expect(screen.getByTestId('views.save')).toBeEnabled();
    // its newest version is sealed with a key this browser does not hold
    act(() =>
      putEvents(t.store, t.org, [
        { ...event(t, t.org, { kind: 'view.profile', ref: OWN }, null), status: 'locked', body: null },
      ]),
    );
    fireEvent.click(screen.getByTestId('views.save'));
    await waitFor(() => expect(screen.getByTestId('views.error')).toHaveAttribute('data-code', 'view_locked'));
    expect(screen.getByTestId('views.error').textContent).toBe(
      'Its newest version cannot be read here – it is sealed with a key this browser does not hold, or it does not fit the format this browser knows – so it cannot be changed here.',
    );
    expect(await written(t)).toEqual([]);
  });

  it('offers no change of the own view while its newest version cannot be read', async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000da';
    const body = { name: 'Mine', shared: false, mode: 'list', filters: {}, columns: [], sort: DEFAULT_SORT };
    putEvents(t.store, t.org, [event(t, t.org, { kind: 'view.profile', ref: OWN }, body)]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    chooseView(OWN);
    // a failed read, never a failed save
    await waitFor(() => expect(screen.getByTestId('views.load-error')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.getByTestId('views.load-error').textContent).toBe(
      'The newest version could not be read: Service unavailable',
    );
    expect(screen.queryByTestId('views.error')).toBeNull();
    for (const control of ['views.save', 'views.rename', 'views.share', 'views.delete']) {
      expect(screen.getByTestId(control)).toBeDisabled();
    }
    // "Save as …" makes a new view and needs no newest version
    expect(screen.getByTestId('views.save-as')).toBeEnabled();
  });

  it('lists at most ten views in the shared Picker, narrowed by a search', async () => {
    const { t } = await world();
    const id = (index: number) => `0190f000-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`;
    putEvents(
      t.store,
      t.org,
      Array.from({ length: 25 }, (_, index) =>
        event(
          t,
          t.org,
          { kind: 'view.profile', ref: id(index) },
          { name: `View ${String(index).padStart(2, '0')}`, shared: false, mode: 'list', filters: {}, columns: [] },
        ),
      ),
    );
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    // "No saved view" and the first ten of the 26 views by name; no view applied, no line names one
    expect(viewChoices()).toHaveLength(11);
    expect(screen.getByTestId('views.picker.more').textContent).toBe('Showing 10 of 26 – type to narrow the list');
    expect(screen.queryByTestId('views.applied')).toBeNull();
    fireEvent.change(screen.getByTestId('views.picker.search'), { target: { value: 'view 24' } });
    expect(viewChoices()).toEqual(['No saved view', 'View 24']);
    expect(screen.queryByTestId('views.picker.more')).toBeNull();
    chooseView(id(24));
    expect(appliedView()).toBe(id(24));
    // the applied view is named once, by the line; the picker offers only the others
    expect(screen.queryAllByTestId('views.option')).toHaveLength(0);
    expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: View 24');
    // a search that leaves the applied view out keeps it applied, and the line still names it
    fireEvent.change(screen.getByTestId('views.picker.search'), { target: { value: 'view 01' } });
    expect(viewChoices()).toEqual(['No saved view', 'View 01']);
    expect(appliedView()).toBe(id(24));
    expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: View 24');
    // without a search the applied view lies beyond the first ten listed: the line names it all the same
    fireEvent.change(screen.getByTestId('views.picker.search'), { target: { value: '' } });
    expect(viewChoices()).toHaveLength(11);
    expect(screen.queryAllByTestId('views.option').some((node) => node.getAttribute('data-view') === id(24))).toBe(
      false,
    );
    expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: View 24');
    // "No saved view": the line is gone
    chooseView('');
    expect(screen.queryByTestId('views.applied')).toBeNull();
  });

  it('saves a list ordered by consumption with the default order and says so', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    expect(screen.queryByTestId('views.order-not-kept')).toBeNull();
    fireEvent.change(screen.getByTestId('tasks.overview.sort'), { target: { value: 'tokens' } });
    expect(screen.getByTestId('views.order-not-kept').textContent).toBe(
      'A view keeps no order by consumption: it is saved with the latest activity first.',
    );
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'By tokens' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(async () => expect(await written(t)).toHaveLength(1));
    expect((await written(t))[0]!.sort).toEqual({ column: 'activity', direction: 'desc' });
    // the new view is the applied one at once: the address names it, and the dashboard is not reset to the view as
    // read back (which keeps the latest activity first)
    await waitFor(() => expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: By tokens'));
    expect(screen.getByTestId('tasks.overview.sort')).toHaveValue('tokens');
    // an order the hub has is kept as before
    fireEvent.change(screen.getByTestId('tasks.overview.sort'), { target: { value: 'urgency' } });
    expect(screen.queryByTestId('views.order-not-kept')).toBeNull();
  });

  it('applies every browser filter of a view in the list and shows each with a button to clear it', async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000db';
    const FLAG = '0190f000-0000-7000-8000-0000000000f2';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'topic.fields', ref: TOPIC },
        {
          fields: [
            { id: FIELD, name: 'ID', type: 'text' },
            { id: FLAG, name: 'Flag', type: 'bool' },
          ],
        },
      ),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: OWN },
        {
          name: 'Ranges',
          shared: false,
          mode: 'list',
          filters: {
            topic: TOPIC,
            number: { min: 2 },
            created: { from: '2026-11-01' },
            activity: { to: '2999-12-31' },
            fields: { [FIELD]: { text: 'sec' }, [FLAG]: { bool: 'empty' } },
          },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    // the list holds both tasks of the topic here; the number range leaves only B
    const rowA = taskRow(t, { task_id: A, number: 1, topic_id: TOPIC, status: 'todo', main_session_id: null });
    const rowB = taskRow(t, { task_id: B, number: 2, topic_id: TOPIC, status: 'todo', main_session_id: null });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [rowA, rowB], next_before: null }));
    putEvents(t.store, t.wg, [
      event(t, t.wg, { kind: 'task.fields', task: B }, { values: { [FIELD]: 'SEC-002' }, labels: [] }),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    chooseView(OWN);
    await waitFor(() => expect(titles()).toEqual(['Audit logs']));
    const item = (column: string) =>
      screen.getAllByTestId('tasks.filter.active').find((node) => node.dataset.key === column)!;
    const items = () => screen.getAllByTestId('tasks.filter.active').map((node) => node.textContent);
    // the filters of columns the list does not show are named in words, each clears it; the topic stands in its field
    expect(items()).toHaveLength(5);
    expect(screen.getByTestId('tickets.filter.topic')).toHaveDisplayValue('Security');
    expect(item(fieldColumn(FIELD))).toHaveTextContent('ID: “sec”');
    expect(item(fieldColumn(FLAG))).toHaveTextContent(/^Flag: Empty$/);
    expect(item('number')).toHaveTextContent('#: 2 – …');
    expect(item('created')).toHaveTextContent('Created: 2026-11-01 – …');
    expect(item('activity')).toHaveTextContent('… – 2999-12-31');
    // cleared one by one: the number range, then the text of the field
    const clear = (column: string) => fireEvent.click(item(column));
    expect(item('number')).toHaveAccessibleName('Remove the filter #: 2 – …');
    clear('number');
    expect(items()).toHaveLength(4);
    expect(screen.queryAllByTestId('tasks.filter.active').some((node) => node.dataset.key === 'number')).toBe(false);
    // both keys hold "sec", neither has a flag and both tasks were created after the first of November
    await waitFor(() => expect(titles()).toHaveLength(2));
    clear(fieldColumn(FIELD));
    clear(fieldColumn(FLAG));
    clear('created');
    clear('activity');
    expect(screen.queryByTestId('tasks.filter.actives')).toBeNull();
    fireEvent.change(screen.getByTestId('tickets.filter.topic'), { target: { value: '' } });
  });

  it('replaces every filter of the view of before when another view is applied', async () => {
    const { t } = await world();
    const FULL = '0190f000-0000-7000-8000-0000000000dc';
    const BARE = '0190f000-0000-7000-8000-0000000000dd';
    const FLAG = '0190f000-0000-7000-8000-0000000000f2';
    const view = (ref: string, name: string, filters: Record<string, unknown>, sort: unknown) =>
      event(t, t.org, { kind: 'view.profile', ref }, { name, shared: false, mode: 'list', filters, columns: [], sort });
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'topic.fields', ref: TOPIC },
        {
          fields: [
            { id: FIELD, name: 'ID', type: 'text' },
            { id: FLAG, name: 'Flag', type: 'bool' },
          ],
        },
      ),
      // a view that sets every filter a view can hold: the ones of the address, the column filters with closed values
      // (a range, an answer), a text filter and a sealed free text of the page's state
      view(
        FULL,
        'Everything',
        {
          state: 'idle',
          overview: 'todo',
          status: 'todo',
          urgency: 'high',
          assignee: 'none',
          topic: TOPIC,
          github_repo: 'acme/vault',
          labels: [LABEL],
          mine: true,
          search: 'audit',
          not_unique: true,
          number: { min: 1, max: 5 },
          fields: { [FIELD]: { text: 'sec' }, [FLAG]: { bool: 'empty' } },
        },
        { column: 'created', direction: 'desc' },
      ),
      // a view without any filter, in the default order
      view(BARE, 'Nothing', {}, DEFAULT_SORT),
    ]);
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    const query = () => Object.fromEntries(new URLSearchParams(router.state.location.search));
    const chips = () => screen.queryAllByTestId('tasks.filter.active').map((node) => node.dataset.key);
    chooseView(FULL);
    await waitFor(() => expect(query().view).toBe(FULL));
    expect(query()).toEqual({
      filters: '1',
      view: FULL,
      kept: '1',
      state: 'idle',
      overview: 'todo',
      status: 'todo',
      urgency: 'high',
      assignee: 'none',
      topic: TOPIC,
      labels: LABEL,
      mine: '1',
      not_unique: '1',
      sort: 'created',
      'f.number': '1..5',
      [`f.${fieldColumn(FLAG)}`]: 'empty',
    });
    expect(router.state.location.hash).toBe('#q=audit');
    // the filters with fields stand in them; the filters of columns the list does not show are named in words
    expect(screen.getByTestId('tasks.filter.mine')).toBeChecked();
    expect(screen.getByTestId('tickets.filter.github-repo')).toHaveValue('acme/vault');
    expect(chips()).toEqual(expect.arrayContaining(['number', fieldColumn(FIELD), fieldColumn(FLAG), 'notUnique']));
    // the view without filters: nothing of the view of before is left, in the address or in the page's state
    chooseView(BARE);
    await waitFor(() => expect(query().view).toBe(BARE));
    expect(query()).toEqual({ filters: '1', view: BARE, kept: '1' });
    expect(router.state.location.hash).toBe('');
    expect(chips()).toEqual([]);
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    expect(screen.getByTestId('tasks.filters.more.toggle')).toHaveTextContent(/^More filters and counts$/);
    expect(screen.getByTestId('tickets.filter.github-repo')).toHaveValue('');
    await waitFor(() => expect(titles()).toHaveLength(2));
    // and back, as one step of the history: the filters of the view of before stand in the address again
    await act(async () => router.navigate(-1));
    await waitFor(() => expect(query().view).toBe(FULL));
    expect(query()['f.number']).toBe('1..5');
    expect(query().not_unique).toBe('1');
    // "No saved view" after a view leaves the dashboard as it is: the filters stay, only the view is left
    chooseView('');
    await waitFor(() => expect(query().view).toBeUndefined());
    expect(query()['f.number']).toBe('1..5');
    expect(query().status).toBe('todo');
    expect(chips()).toContain('number');
  });

  it('keeps the applied view in the address: a reload and going back apply it again', async () => {
    const { t } = await world();
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    chooseView(SHARED);
    const viewInAddress = () => new URLSearchParams(router.state.location.search).get('view');
    await waitFor(() => expect(viewInAddress()).toBe(SHARED));
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
    // "No saved view" leaves the address without a view and the dashboard as it is: a change made after applying the
    // view stays (the old address, still there during the router's transition, applies nothing again)
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    chooseView('');
    await waitFor(() => expect(viewInAddress()).toBeNull());
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'list');
    expect(screen.getByTestId('views.none')).toHaveAttribute('aria-pressed', 'true');
    // going back applies it again
    await act(async () => router.navigate(-1));
    await waitFor(() => expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table'));
    expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: Team table (shared with you)');
    // a reload: the address alone applies the view once the views are read
    cleanup();
    mount(t, `?view=${SHARED}`);
    await waitFor(() => expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table'));
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue(TOPIC);
    expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: Team table (shared with you)');
  });

  it('writes the filters of an applied view to the address and keeps the filters an address carries', async () => {
    const { t } = await world();
    const URGENT = '0190f000-0000-7000-8000-0000000000e1';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: URGENT, author: OTHER },
        {
          name: 'My urgent',
          shared: true,
          mode: 'list',
          filters: {
            orgs: [t.org],
            workgroups: [t.wg],
            state: 'idle',
            overview: 'todo',
            status: 'todo',
            urgency: 'urgent',
            mine: true,
            search: 'keys',
          },
          columns: [],
          sort: { column: 'created', direction: 'desc' },
        },
      ),
    ]);
    const query = (router: ReturnType<typeof mount>) =>
      Object.fromEntries(new URLSearchParams(router.state.location.search));
    const filters = {
      org: t.org,
      wg: t.wg,
      state: 'idle',
      overview: 'todo',
      status: 'todo',
      urgency: 'urgent',
      mine: '1',
      sort: 'created',
    };
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    // a view chosen: every filter with closed values in the query, its search in the fragment, a step of the history
    chooseView(URGENT);
    expect(query(router)).toEqual({ filters: '1', ...filters, view: URGENT, kept: '1' });
    expect(router.state.location.hash).toBe('#q=keys');
    expect(router.state.historyAction).toBe('PUSH');
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('keys');
    // a filter changed afterwards changes its parameter and leaves the view applied
    fireEvent.change(screen.getByTestId('tickets.filter.urgency'), { target: { value: '' } });
    expect(query(router)).toEqual({ filters: '1', ...filters, urgency: undefined, view: URGENT, kept: '1' });
    expect(router.state.historyAction).toBe('REPLACE');
    cleanup();
    // a reload of an address the page wrote under the view (it keeps the state itself): exactly these filters,
    // nothing of the view's is taken again
    const reloaded = mount(t, `?view=${URGENT}&kept=1&status=completed`);
    await waitFor(() =>
      expect(screen.getByTestId('views.applied').textContent).toBe('Applied view: My urgent (shared with you)'),
    );
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('completed');
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
    expect(query(reloaded)).toEqual({ view: URGENT, kept: '1', status: 'completed', filters: '1' });
    expect(reloaded.state.location.hash).toBe('');
    cleanup();
    // an address that names the view and a filter without keeping the state (a link written by hand, an address of
    // before): the view as stored, and the filter the address names wins over the view's
    const changed = mount(t, `?view=${URGENT}&status=completed`);
    await waitFor(() =>
      expect(query(changed)).toEqual({ view: URGENT, kept: '1', filters: '1', ...filters, status: 'completed' }),
    );
    expect(changed.state.location.hash).toBe('#q=keys');
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('completed');
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('urgent');
    cleanup();
    // an address that names the view alone (a link, a bookmark) takes the view's filters
    const linked = mount(t, `?view=${URGENT}`);
    await waitFor(() => expect(query(linked)).toEqual({ view: URGENT, kept: '1', filters: '1', ...filters }));
    expect(linked.state.location.hash).toBe('#q=keys');
    expect(linked.state.historyAction).toBe('REPLACE');
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('keys');
    cleanup();
    // an address that names the view and a column filter without a value (`f.<column>=`): the write removes that key,
    // and the adoption ends with it – a filter changed afterwards stands in the address and stays there
    const empty = mount(t, `?view=${URGENT}&f.number=`);
    await waitFor(() => expect(query(empty)).toEqual({ view: URGENT, kept: '1', filters: '1', ...filters }));
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('urgent');
    fireEvent.change(screen.getByTestId('tickets.filter.urgency'), { target: { value: 'high' } });
    expect(query(empty)).toEqual({ view: URGENT, kept: '1', filters: '1', ...filters, urgency: 'high' });
    // also once every effect of the change ran: nothing writes the view's value back
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(query(empty)).toEqual({ view: URGENT, kept: '1', filters: '1', ...filters, urgency: 'high' });
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('high');
    fireEvent.change(screen.getByTestId('tickets.filter.urgency'), { target: { value: '' } });
    expect(query(empty)).toEqual({ view: URGENT, kept: '1', filters: '1', ...filters, urgency: undefined });
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
  });

  it('names a choice filter by the number chosen and a yes/no filter by its answer', async () => {
    const { t } = await world();
    const OWN = '0190f000-0000-7000-8000-0000000000dd';
    const FLAG = '0190f000-0000-7000-8000-0000000000f3';
    const SIZE = '0190f000-0000-7000-8000-0000000000f4';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'topic.fields', ref: TOPIC },
        {
          fields: [
            { id: FLAG, name: 'Flag', type: 'bool' },
            {
              id: SIZE,
              name: 'Size',
              type: 'single',
              options: [{ id: '5ad71f3e-b844-7b28-850b-38dbcd6bc028', label: 'Small' }],
            },
          ],
        },
      ),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: OWN },
        {
          name: 'Choices',
          shared: false,
          mode: 'list',
          filters: {
            topic: TOPIC,
            fields: { [FLAG]: { bool: 'no' }, [SIZE]: { options: ['5ad71f3e-b844-7b28-850b-38dbcd6bc028'] } },
          },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    // "No saved view" while none is applied changes nothing, not the address either
    chooseView('');
    expect(router.state.location.search).toBe('?filters=1');
    chooseView(OWN);
    await waitFor(() => expect(screen.getAllByTestId('tasks.filter.active')).toHaveLength(2));
    expect(screen.getAllByTestId('tasks.filter.active').map((node) => node.textContent)).toEqual([
      'Flag: No',
      'Size: 1 chosen',
    ]);
    expect(screen.getByTestId('tickets.filter.topic')).toHaveDisplayValue('Security');
  });

  it('keeps the labels, "Only not unique" and the column filters with closed values in the address', async () => {
    const { t } = await world();
    const RICH = '0190f000-0000-7000-8000-0000000000de';
    const FLAG = '0190f000-0000-7000-8000-0000000000f3';
    const SIZE = '0190f000-0000-7000-8000-0000000000f4';
    const SMALL = '5ad71f3e-b844-7b28-850b-38dbcd6bc028';
    const POINTS = '0190f000-0000-7000-8000-0000000000f5';
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'topic.fields', ref: TOPIC },
        {
          fields: [
            { id: FIELD, name: 'Key', type: 'text' },
            { id: FLAG, name: 'Flag', type: 'bool' },
            { id: SIZE, name: 'Size', type: 'single', options: [{ id: SMALL, label: 'Small' }] },
            { id: POINTS, name: 'Points', type: 'integer' },
          ],
        },
      ),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: RICH },
        {
          name: 'Rich',
          shared: false,
          mode: 'list',
          filters: {
            topic: TOPIC,
            labels: [LABEL],
            not_unique: true,
            number: { min: 1, max: 5 },
            fields: {
              [FIELD]: { text: 'sec-' },
              [FLAG]: { bool: 'no' },
              [SIZE]: { options: [SMALL] },
              [POINTS]: { min: 37, max: 41 },
            },
          },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    const query = (router: ReturnType<typeof mount>) =>
      Object.fromEntries(new URLSearchParams(router.state.location.search));
    const chipKeys = () => screen.queryAllByTestId('tasks.filter.active').map((node) => node.dataset.key);
    const chip = (key: string) =>
      screen.getAllByTestId('tasks.filter.active').find((node) => node.dataset.key === key)!;
    const closed = {
      topic: TOPIC,
      labels: LABEL,
      not_unique: '1',
      'f.number': '1..5',
      [`f.${fieldColumn(FLAG)}`]: 'no',
      [`f.${fieldColumn(SIZE)}`]: SMALL,
    };
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    chooseView(RICH);
    // every filter with closed values is a parameter of the query: the labels and "Only not unique", and one
    // parameter per column – the range of a column the hub knows, yes / no, the chosen options by their IDs
    expect(query(router)).toEqual({ filters: '1', ...closed, view: RICH, kept: '1' });
    // the text filter of a column is sealed content: it applies, and never stands in the address
    expect(chipKeys()).toEqual([
      fieldColumn(FLAG),
      fieldColumn(SIZE),
      'number',
      fieldColumn(FIELD),
      fieldColumn(POINTS),
      'notUnique',
    ]);
    expect(chip(fieldColumn(FIELD))).toHaveTextContent('Key: “sec-”');
    expect(`${router.state.location.search}${router.state.location.hash}`).not.toContain('sec-');
    // the range of a custom field is free input about sealed values: it applies, is named as a chip and never
    // stands in the address, which reaches the hub on a reload
    expect(chip(fieldColumn(POINTS))).toHaveTextContent('Points: 37 – 41');
    expect(router.state.location.search).not.toContain(POINTS);
    expect(router.state.location.search).not.toMatch(/37|41/);
    // a removed chip removes its parameter
    fireEvent.click(chip(fieldColumn(FLAG)));
    expect(query(router)).toEqual({
      filters: '1',
      ...closed,
      [`f.${fieldColumn(FLAG)}`]: undefined,
      view: RICH,
      kept: '1',
    });
    expect(chipKeys()).not.toContain(fieldColumn(FLAG));
    // a reload restores the list from its address: the filters as they were left, not the view's again
    const { filters: _open, ...kept } = query(router);
    cleanup();
    const again = mount(t, `?${new URLSearchParams(kept).toString()}`);
    await waitFor(() =>
      expect(chipKeys()).toEqual([fieldColumn(SIZE), 'number', fieldColumn(FIELD), fieldColumn(POINTS), 'notUnique']),
    );
    expect(chip('number')).toHaveTextContent('1 – 5');
    expect(chip(fieldColumn(SIZE))).toHaveTextContent('Size: 1 chosen');
    expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('1 chosen');
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue(TOPIC);
    // each named filter removes its parameter; the text filter and the field's range of the page's state go without
    // a change of the address
    fireEvent.click(chip('notUnique'));
    expect(query(again)).not.toHaveProperty('not_unique');
    fireEvent.click(chip('number'));
    expect(query(again)).not.toHaveProperty('f.number');
    const before = again.state.location.search;
    fireEvent.click(chip(fieldColumn(FIELD)));
    fireEvent.click(chip(fieldColumn(POINTS)));
    expect(again.state.location.search).toBe(before);
    expect(chipKeys()).toEqual([fieldColumn(SIZE)]);
    // "Reset" clears the column filters of the address with every other filter
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(query(again)).toEqual({ view: RICH, kept: '1', filters: '1' });
    expect(chipKeys()).toEqual([]);
    cleanup();
    // an address that names the view alone takes the view's filters, the ones of its columns too
    const linked = mount(t, `?view=${RICH}`);
    await waitFor(() => expect(query(linked)).toEqual({ view: RICH, kept: '1', filters: '1', ...closed }));
    expect(chipKeys()).toContain(fieldColumn(FIELD));
    cleanup();
    // values that are no closed values of a column filter nothing
    mount(
      t,
      `?f.number=one..two&f.title=x&f.${fieldColumn(FLAG)}=maybe&f.created=2026-13-99..&f.${fieldColumn(POINTS)}=37..41&labels=${LABEL}&not_unique=yes`,
    );
    await waitFor(() => expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('1 chosen'));
    expect(chipKeys()).toEqual([]);
  });

  it('applies no view for an address that names none of the views read', async () => {
    const { t } = await world();
    const UNKNOWN = '0190f000-0000-7000-8000-0000000000d9';
    mount(t, `?view=${UNKNOWN}`);
    await waitFor(() => expect(titles()).toHaveLength(2));
    // the view is looked for by its ref (beyond the bounded pull of the views): the hub has none
    await waitFor(() =>
      expect(t.client.of(`GET /v1/scopes/${t.org}/events`).some((call) => call.target.includes(`ref=${UNKNOWN}`))).toBe(
        true,
      ),
    );
    expect(viewChoices()).toEqual(['No saved view', 'Team table (shared with you)']);
    expect(screen.getByTestId('views.none')).toHaveAttribute('aria-pressed', 'true');
    expect(appliedView()).toBe('');
    expect(screen.queryByTestId('views.applied')).toBeNull();
    expect(screen.queryByTestId('views.save')).toBeNull();
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'list');
  });

  it('offers every chosen label in the label filter: several and archived ones, each to clear', async () => {
    const { t } = await world();
    const OLD = '0190f000-0000-7000-8000-0000000000e2';
    const OWN = '0190f000-0000-7000-8000-0000000000dc';
    putEvents(t.store, t.org, [
      event(t, t.org, { kind: 'label.profile', ref: OLD }, { name: 'Legacy', color: 'gray', archived: true }),
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: OWN },
        {
          name: 'Two labels',
          shared: false,
          mode: 'list',
          filters: { labels: [LABEL, OLD] },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(2));
    // the archived label is not offered while not chosen
    fireEvent.click(screen.getByTestId('tasks.filter.label'));
    const offered = () =>
      screen
        .getAllByTestId('tasks.filter.label.picker.option')
        .map((node) => [node.dataset.label, node.parentElement!.textContent]);
    expect(offered()).toEqual([[LABEL, 'Backend']]);
    fireEvent.click(screen.getByTestId('tasks.filter.label'));
    chooseView(OWN);
    // both labels chosen: "2 chosen", not "Any"; no task holds both
    await waitFor(() => expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('2 chosen'));
    // the label filter stands behind "More filters and counts" in its field, no chip
    expect(screen.queryAllByTestId('tasks.filter.active').some((node) => node.dataset.key === 'labels')).toBe(false);
    fireEvent.click(screen.getByTestId('tasks.filter.label'));
    expect(offered()).toEqual([
      [LABEL, 'Backend'],
      [OLD, 'Legacy (archived)'],
    ]);
    // the archived label is cleared like any other, and is then no longer offered
    fireEvent.click(
      screen.getAllByTestId('tasks.filter.label.picker.option').find((node) => node.dataset.label === OLD)!,
    );
    expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('1 chosen');
    await waitFor(() => expect(titles()).toEqual(['Rotate keys']));
    expect(offered()).toEqual([[LABEL, 'Backend']]);
    // "Reset" clears the label filter as a whole
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    await waitFor(() => expect(titles()).toHaveLength(2));
    expect(screen.getByTestId('tasks.filter.label')).toHaveTextContent('All');
  });
});
