// U-WEB-ui-tasks (captured tasks, E-41, ADR-107 section 7) in jsdom against the core test world: "Capture task" (the
// fields, a topic created inline, the workgroup choice, the retry with the same request, refusals), the ticket filters
// (hub query and browser filters), the row badges, and the task page's fields panel (edit, status, "Start agent").
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { type ReactNode, useState } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { openEvent } from '../../src/core/crypto/event';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { createI18n } from '../../src/core/i18n';
import { epochKey, WG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskFields } from '../../src/ui/screens/task/TaskFields';
import { CaptureForm } from '../../src/ui/screens/tasks/CaptureForm';
import { EMPTY_VALUES, TicketForm } from '../../src/ui/screens/tasks/TicketForm';
import { FilterBar } from '../../src/ui/calm/FilterBar';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import {
  NO_FILTERS,
  ticketFiltered,
  type TicketFilterValues,
  TicketFilters,
  useTicketChips,
} from '../../src/ui/screens/tasks/TicketFilters';
import { TaskListAllScreen, TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { record } from '../core/attention/rows';
import { idOf } from '../core/log/world';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { choices, choose, chooseValue } from './lists/choose';
import { explained } from './explained';

const TASK = '0190f000-0000-7000-8000-000000000001';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';

function mount(t: TaskWorld, path: string, routes: { path: string; element: ReactNode }[], locale: 'en' | 'de' = 'en') {
  const router = createMemoryRouter([...routes, { path: '*', element: <p data-testid="elsewhere" /> }], {
    initialEntries: [path],
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

function event(t: TaskWorld, scope: string, seq: number, header: Record<string, unknown>, body: unknown): EventEntry {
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

/** Ada's org with names, a topic, a workgroup "Research" and an empty task list per workgroup. */
async function world() {
  const t = await taskWorld();
  const research = await idOf('research');
  await t.world.batch(t.ada, [{ type: 'wg_create', wg: research, epoch: 1 }]);
  setLog(t.store, t.org, t.world.log!);
  putEvents(t.store, t.org, [
    event(t, t.org, 1, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
    event(t, t.org, 2, { kind: 'wg.profile', wg: research }, { name: 'Research' }),
    event(t, t.org, 3, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
    event(t, t.org, 4, { kind: 'topic.profile', ref: TOPIC }, { name: 'Billing' }),
  ]);
  putEvents(t.store, t.wg, [
    event(
      t,
      t.wg,
      1,
      { kind: 'settings.workgroup', wg: t.wg },
      {
        repositories: ['dfxswiss/agent'],
        protected_branches: [],
        pr_draft_default: true,
      },
    ),
  ]);
  const listed: string[] = [];
  for (const wg of [t.wg, research]) {
    t.client.on(`GET /v1/workgroups/${wg}/tasks`, (_body, target) => {
      listed.push(target);
      return { tasks: [], next_before: null };
    });
  }
  for (const scope of [t.org, t.wg, research]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
  }
  t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
  return { t, research, listed };
}

const captureRoutes = (t: TaskWorld, wgs: string[]) => [
  {
    path: '/o/:org/capture',
    element: <CaptureForm org={t.org} wgs={wgs} name={(wg) => (wg === t.wg ? 'Default' : 'Research')} />,
  },
  { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
];

describe('capture task', () => {
  it('captures a task with every field and a topic created inline, then links it', async () => {
    const { t, research } = await world();
    let created = 0;
    t.client.on('POST /v1/events', () => {
      created += 1;
      return { results: [{ id: 'x', scope_id: t.org, scope_seq: 10 + created }] };
    });
    t.client.on('POST /v1/tasks', (body) => ({
      task: taskRow(t, { task_id: (body as { task_id: string }).task_id, wg_id: t.wg, main_session_id: null }),
      session: null,
      events: [{ id: 'm', scope_id: t.wg, scope_seq: 1 }],
    }));
    const router = mount(t, `/o/${t.org}/capture`, captureRoutes(t, [t.wg, research]));
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    const form = screen.getByTestId('tickets.capture');
    expect(screen.getByTestId('tickets.capture.submit')).toBeDisabled();
    // the workgroup choice (the test world holds the key of the default workgroup only)
    fireEvent.change(screen.getByTestId('tickets.capture.wg'), { target: { value: research } });
    expect(screen.getByTestId('tickets.capture.wg')).toHaveValue(research);
    fireEvent.change(screen.getByTestId('tickets.capture.wg'), { target: { value: t.wg } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Review invoices' } });
    fireEvent.change(screen.getByTestId('tickets.capture.description'), { target: { value: 'All of them' } });
    fireEvent.change(screen.getByTestId('tickets.capture.person'), { target: { value: t.me.id } });
    expect(within(screen.getByTestId('tickets.capture.person')).getAllByRole('option')[1]).toHaveTextContent('Ada');
    // a repository fills an empty organisation with its owner, not a set one
    fireEvent.change(screen.getByTestId('tickets.capture.github-repo'), { target: { value: 'DFXswiss/agent' } });
    expect(screen.getByTestId('tickets.capture.github-org')).toHaveValue('DFXswiss');
    fireEvent.change(screen.getByTestId('tickets.capture.github-repo'), { target: { value: 'other/web' } });
    expect(screen.getByTestId('tickets.capture.github-org')).toHaveValue('DFXswiss');
    fireEvent.change(screen.getByTestId('tickets.capture.github-repo'), { target: { value: 'DFXswiss/agent' } });
    fireEvent.change(screen.getByTestId('tickets.capture.urgency'), { target: { value: 'urgent' } });
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: '#new' } });
    expect(screen.getByTestId('tickets.capture.topic.create')).toBeDisabled();
    fireEvent.change(screen.getByTestId('tickets.capture.topic.name'), { target: { value: 'Payroll' } });
    fireEvent.click(screen.getByTestId('tickets.capture.topic.create'));
    await waitFor(() => expect(screen.queryByTestId('tickets.capture.topic.name')).toBeNull());
    const topic = (screen.getByTestId('tickets.capture.topic') as HTMLSelectElement).value;
    expect(topic).not.toBe('');
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: TOPIC } });
    fireEvent.submit(form);
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    const body = t.client.of('POST /v1/tasks')[0]!.body as Record<string, unknown>;
    expect(body).toMatchObject({ wg_id: t.wg, urgency: 'urgent', assignee_id: t.me.id, topic_id: TOPIC });
    expect(body.events).toHaveLength(1);
    expect(screen.queryByTestId('tickets.capture')).toBeNull();
    fireEvent.click(screen.getByTestId('tickets.capture.show'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${body.task_id as string}`));
  });

  it('searches more than ten topics, with "New topic" before them', async () => {
    const { t } = await world();
    putEvents(
      t.store,
      t.org,
      Array.from({ length: 12 }, (_, index) =>
        event(
          t,
          t.org,
          20 + index,
          { kind: 'topic.profile', ref: `0190f000-0000-7000-8000-0000000009${String(index).padStart(2, '0')}` },
          { name: `Area ${String(index).padStart(2, '0')}` },
        ),
      ),
    );
    mount(t, `/o/${t.org}/capture`, captureRoutes(t, [t.wg]));
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    const topic = screen.getByTestId('tickets.capture.topic');
    fireEvent.click(topic);
    expect(
      choices(topic)
        .slice(0, 3)
        .map((option) => option.textContent),
    ).toEqual(['No topic', 'New topic …', 'Area 00']);
    choose(topic, 'Area 11');
    expect(topic).toHaveValue('Area 11');
    choose(topic, 'New topic …');
    expect(screen.getByTestId('tickets.capture.topic.name')).toBeInTheDocument();
  });

  it('repeats the same request after a failure, explains invalid input and refusals, and cancels', async () => {
    const { t } = await world();
    let fail: HubError | null = new HubError('unavailable', 503);
    t.client.on('POST /v1/tasks', (body) => {
      if (fail !== null) throw fail;
      return { task: taskRow(t, { task_id: (body as { task_id: string }).task_id }), session: null, events: [] };
    });
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    mount(t, `/o/${t.org}/capture`, captureRoutes(t, [t.wg]), 'de');
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.queryByTestId('tickets.capture.wg')).toBeNull();
    expect(screen.getByTestId('tickets.capture')).toHaveTextContent('Task erfassen');
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: '#new' } });
    fireEvent.change(screen.getByTestId('tickets.capture.topic.name'), { target: { value: 'Payroll' } });
    fireEvent.click(screen.getByTestId('tickets.capture.topic.create'));
    expect(await screen.findByTestId('tickets.capture.topic.error')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.change(screen.getByTestId('tickets.capture.topic'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Title' } });
    fireEvent.change(screen.getByTestId('tickets.capture.github-org'), { target: { value: '-bad' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveTextContent('Prüfe die Felder');
    fireEvent.change(screen.getByTestId('tickets.capture.github-org'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() =>
      expect(screen.getByTestId('tickets.capture.error')).toHaveAttribute('data-code', 'unavailable'),
    );
    fail = null;
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.done')).toBeInTheDocument());
    const [first, second] = t.client.of('POST /v1/tasks');
    expect(second!.body).toBe(first!.body);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    expect(screen.queryByTestId('tickets.capture.done')).toBeNull();
    fireEvent.click(screen.getByTestId('tickets.capture.cancel'));
    expect(screen.queryByTestId('tickets.capture')).toBeNull();
  });

  it('is not offered without a writable workgroup', async () => {
    const { t } = await world();
    mount(t, `/o/${t.org}/capture`, captureRoutes(t, []));
    expect(screen.queryByTestId('tickets.capture.open')).toBeNull();
  });
});

describe('ticket filters and rows', () => {
  it('sends status, urgency, person and topic to the hub and filters GitHub fields in the browser', async () => {
    const { t, listed } = await world();
    // each row brings the hub's attention record (its state word, contracts/changes/ATTENTION-STATE.md)
    const rows = [
      taskRow(t, { task_id: 'a', status: 'todo', urgency: 'high', assignee_id: t.me.id, topic_id: TOPIC }),
      taskRow(t, { task_id: 'b', topic_id: 'unknown-topic', assignee_id: '0190f000-0000-7000-8000-0000000000ee' }),
    ].map((row) => ({ ...row, attention: record(row.task_id, { category: 'working', reason: 'working' }) }));
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      listed.push(target);
      // the hub filters: no row matches all four filters below
      return { tasks: target.includes('status=') ? [] : rows, next_before: null };
    });
    putEvents(t.store, t.wg, [
      event(t, t.wg, 2, { kind: 'task.meta', task: 'a' }, { title: 'Alpha', github_org: 'acme' }),
      event(t, t.wg, 3, { kind: 'task.meta', task: 'b' }, { title: 'Beta' }),
    ]);
    const router = mount(t, `/o/${t.org}/w/${t.wg}`, [
      { path: '/o/:org/w/:wg', element: <TaskListScreen /> },
      { path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> },
    ]);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    // newest first: the same activity time, then the higher task ID ("b" before "a")
    const [beta, alpha] = screen.getAllByTestId('tasks.row');
    expect(beta).toHaveAttribute('data-task', 'b');
    expect(alpha).toHaveAttribute('data-task', 'a');
    // the rows are the card table of the design (title, state, last activity): the ticket fields stand on the task's
    // page and in the preview of the Tasks page, not in the row
    for (const fact of ['status', 'urgency', 'person', 'topic'])
      expect(within(alpha!).queryByTestId(`tasks.row.${fact}`)).toBeNull();
    // the row's one state of the agent in the words of the design, never a ticket status
    expect(within(beta!).getByTestId('tasks.row.state')).not.toHaveTextContent(/In progress|Idle|Ready|Begun/);
    expect(within(beta!).getByTestId('tasks.row.state')).toHaveAttribute('data-agent', 'working');
    // the task row is kept without the record; the record lives in the attention store
    expect(t.store.getState().tasks.tasks.b).not.toHaveProperty('attention');
    expect(t.store.getState().attention.rows.b!.agent_state).toBe('working');
    // "Capture task" stands with the composer behind the one control "New task" of the landing page, which has no
    // filters: they are the sub-page's
    expect(screen.queryByTestId('tickets.capture.open')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks.new.toggle'));
    expect(within(screen.getByTestId('tasks.new.panel')).getByTestId('tickets.capture.open')).toBeInTheDocument();
    expect(screen.queryByTestId('calm.filter')).toBeNull();
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/all`));
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    // every other filter than the state stands behind "More filters" of the one bar: the ticket status as a filter
    // of the bar, the other ticket filters with their own controls
    const status = () =>
      screen.getAllByTestId('calm.filter.select').find((node) => node.dataset.key === 'status') as HTMLSelectElement;
    const more = () => screen.getByTestId('calm.filter.more');
    expect(screen.getAllByTestId('calm.filter.select').map((node) => node.dataset.key)).toEqual(['state']);
    expect(more()).toHaveTextContent(/^More filters$/);
    expect(screen.queryByTestId('tickets.filter.urgency')).toBeNull();
    fireEvent.click(more());
    expect(router.state.location.search).toBe('?filters=1');
    expect(screen.queryByTestId('tickets.filter.status')).toBeNull();
    fireEvent.change(status(), { target: { value: 'todo' } });
    for (const [name, value] of [
      ['urgency', 'high'],
      ['assignee', 'none'],
      ['topic', TOPIC],
    ] as const) {
      fireEvent.change(screen.getByTestId(`tickets.filter.${name}`), { target: { value } });
    }
    await waitFor(() =>
      expect(listed.at(-1)).toContain(`status=todo&urgency=high&assignee=none&topic=${TOPIC}&limit=50`),
    );
    // every active filter is a chip of the one bar, and "More filters" names how many of them it holds
    expect(more()).toHaveTextContent(/^More filters \(4 active\)$/);
    const chips = () => screen.queryAllByTestId('calm.filter.chip');
    expect(chips().map((node) => [node.dataset.key, node.textContent])).toEqual([
      ['status', 'Ticket status: To do'],
      ['urgency', 'Urgency: High'],
      ['assignee', 'Person: Nobody'],
      ['topic', 'Topic: Billing'],
    ]);
    // every filter stands in the query of the address, one parameter each
    expect(router.state.location.search).toBe(`?filters=1&status=todo&urgency=high&assignee=none&topic=${TOPIC}`);
    // a chip clears its filter and its parameter
    fireEvent.click(chips()[1]!);
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
    expect(chips().map((node) => node.dataset.key)).toEqual(['status', 'assignee', 'topic']);
    expect(router.state.location.search).toBe(`?filters=1&status=todo&assignee=none&topic=${TOPIC}`);
    // the one "Reset" clears every filter of the list
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(status()).toHaveValue('');
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue('');
    expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
    expect(router.state.location.search).toBe('?filters=1');
    fireEvent.change(screen.getByTestId('tickets.filter.github-org'), { target: { value: 'ACME' } });
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.title').map((n) => n.textContent)).toEqual(['Alpha']));
    fireEvent.change(screen.getByTestId('tickets.filter.github-repo'), { target: { value: 'acme/web' } });
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    // only sealed free texts are set, which the address never holds: they are chips, and "Reset" clears them
    expect(chips().map((node) => node.dataset.key)).toEqual(['githubOrg', 'githubRepo']);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(screen.getByTestId('tickets.filter.github-repo')).toHaveValue('');
    expect(screen.getByTestId('tickets.filter.github-org')).toHaveValue('');
    // "More filters" closes again: the address names it no more
    fireEvent.click(screen.getByTestId('calm.filter.done'));
    expect(router.state.location.search).toBe('');
    expect(screen.queryByTestId('tickets.filter.urgency')).toBeNull();
  });

  it('offers capture on the overview with the writable workgroups and filters there too', async () => {
    const { t, research, listed } = await world();
    // the full list, with "More filters" opened by the address
    mount(t, `/o/${t.org}/tasks/all?filters=1`, [{ path: '/o/:org/tasks/all', element: <OverviewScreen /> }]);
    fireEvent.click(await screen.findByTestId('tickets.capture.open'));
    const options = within(screen.getByTestId('tickets.capture.wg')).getAllByRole('option');
    expect(options.map((node) => node.getAttribute('value'))).toEqual([t.wg, research]);
    fireEvent.change(screen.getByTestId('tickets.filter.urgency'), { target: { value: 'low' } });
    await waitFor(() => expect(listed.some((target) => target.includes('urgency=low'))).toBe(true));
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    // the urgency stands behind "More filters and counts", no chip: the filter card's "Reset" clears it
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
  });
});

describe('the ticket filters and their chips', () => {
  function Harness({ org, skip }: { readonly org: string; readonly skip?: ReadonlySet<string> }) {
    const [values, setValues] = useState<TicketFilterValues>(NO_FILTERS);
    const chips = useTicketChips(org, values, setValues, skip);
    return (
      <>
        <TicketFilters org={org} values={values} onChange={setValues} />
        <FilterBar
          filters={[]}
          values={{}}
          onChange={() => undefined}
          onReset={() => undefined}
          custom={{ controls: null, chips }}
          testId="chips"
        />
        <output data-testid="filtered">{String(ticketFiltered(values))}</output>
      </>
    );
  }
  const chips = () => screen.queryAllByTestId('chips.chip').map((node) => [node.dataset.key, node.textContent]);
  const set = (name: string, value: string) =>
    fireEvent.change(screen.getByTestId(`tickets.filter.${name}`), { target: { value } });

  it('offers the people and topics of the one organization and names every set filter as a chip', async () => {
    const { t } = await world();
    mount(t, '/x', [{ path: '/x', element: <Harness org={t.org} /> }]);
    const options = (name: string) =>
      within(screen.getByTestId(`tickets.filter.${name}`))
        .getAllByRole('option')
        .map((node) => node.textContent);
    await waitFor(() => expect(options('assignee')).toEqual(['All', 'Nobody', 'Ada']));
    expect(options('topic')).toEqual(['All', 'No topic', 'Billing']);
    // without the hub's counts the situations of the open tasks carry no number
    const overview = screen.getByTestId('tickets.filter.overview');
    fireEvent.change(overview, { target: { value: 'an answer' } });
    expect(choices(overview).map((option) => option.textContent)).toEqual(['Waiting for an answer']);
    fireEvent.keyDown(overview, { key: 'Escape' });
    expect(screen.queryByTestId('chips.chips')).toBeNull();
    expect(screen.getByTestId('filtered').textContent).toBe('false');
    chooseValue(overview, 'answer', 'an answer');
    set('status', 'todo');
    set('urgency', 'high');
    set('assignee', t.me.id);
    set('topic', TOPIC);
    set('github-org', ' acme ');
    set('github-repo', 'acme/web');
    expect(chips()).toEqual([
      ['overview', 'Open tasks: Waiting for an answer'],
      ['status', 'Ticket status: To do'],
      ['urgency', 'Urgency: High'],
      ['assignee', 'Person: Ada'],
      ['topic', 'Topic: Billing'],
      ['githubOrg', 'GitHub organisation: acme'],
      ['githubRepo', 'Repository: acme/web'],
    ]);
    expect(screen.getByTestId('chips')).toHaveAttribute('data-active', '7');
    expect(screen.getByTestId('filtered').textContent).toBe('true');
    // "nobody" and "no topic" in the words of their controls
    set('assignee', 'none');
    set('topic', 'none');
    expect(chips().slice(3, 5)).toEqual([
      ['assignee', 'Person: Nobody'],
      ['topic', 'Topic: No topic'],
    ]);
    // a text of blanks alone is no filter
    set('github-org', '   ');
    expect(chips().map(([key]) => key)).not.toContain('githubOrg');
    // a chip removes exactly its filter
    const chip = (key: string) => screen.getAllByTestId('chips.chip').find((node) => node.dataset.key === key)!;
    expect(chip('assignee')).toHaveAccessibleName('Remove the filter Person: Nobody');
    fireEvent.click(chip('assignee'));
    expect(screen.getByTestId('tickets.filter.assignee')).toHaveValue('');
    expect(screen.getByTestId('tickets.filter.topic')).toHaveValue('none');
    for (const key of ['overview', 'status', 'urgency', 'topic', 'githubRepo']) fireEvent.click(chip(key));
    expect(screen.queryByTestId('chips.chips')).toBeNull();
    expect(screen.getByTestId('tickets.filter.github-repo')).toHaveValue('');
    expect(screen.getByTestId('filtered').textContent).toBe('false');
  });

  it('keeps every select at most 280 px wide from sm and its field within the page, whatever its longest choice', async () => {
    const { t } = await world();
    mount(t, '/x', [{ path: '/x', element: <Harness org={t.org} /> }]);
    // jsdom has no layout: the classes that bound a long person's or topic's name (devices/task-overview.spec.ts)
    for (const name of ['overview', 'status', 'urgency', 'assignee', 'topic']) {
      const select = screen.getByTestId(`tickets.filter.${name}`);
      expect(select.classList).toContain('max-w-full');
      expect(select.classList).toContain('sm:max-w-[280px]');
      // the field of a native select, the frame of a searched one
      expect(select.closest('div.max-w-full')!.classList).toContain('min-w-0');
    }
  });

  it('says in words that the person or the topic an address names is unknown, never as an ID', async () => {
    const { t } = await world();
    const gone = '0190f000-0000-7000-8000-0000000000ee';
    mount(t, `/o/${t.org}/w/${t.wg}/all?assignee=${gone}&topic=${gone}`, [
      { path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> },
    ]);
    const chips = await screen.findAllByTestId('calm.filter.chip');
    expect(chips.map((chip) => chip.textContent)).toEqual(['Person: Unknown person', 'Topic: Unknown topic']);
  });

  it('leaves out the chips of the filters another control names', async () => {
    const { t } = await world();
    mount(t, '/x', [{ path: '/x', element: <Harness org={t.org} skip={new Set(['status'])} /> }]);
    set('status', 'todo');
    set('urgency', 'low');
    expect(chips()).toEqual([['urgency', 'Urgency: Low']]);
  });
});

describe('the fields panel of the task page', () => {
  function panel(t: TaskWorld, row: TaskRow, writer = true) {
    act(() => putTasks(t.store, [row]));
    const Panel = () => (
      <TaskFields row={t.store.getState().tasks.tasks[row.task_id]!} writer={writer} directory={EMPTY_DIRECTORY} />
    );
    return mount(t, '/x', [{ path: '/x', element: <Panel /> }]);
  }

  it('shows the fields and edits the sealed and the hub fields', async () => {
    const { t } = await world();
    const row = taskRow(t, { state: 'idle', main_session_id: null, status: 'todo', topic_id: TOPIC }) as TaskRow;
    putEvents(t.store, t.wg, [
      event(t, t.wg, 2, { kind: 'task.meta', task: TASK }, { title: 'Alpha', description: 'Text', github_org: 'acme' }),
    ]);
    t.client
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 5 }] }))
      .on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }))
      .on(`PUT /v1/tasks/${TASK}/fields`, (body) => ({ task: { ...row, ...(body as object) } }));
    panel(t, row);
    expect(screen.getByTestId('task.fields.person')).toHaveTextContent('Nobody');
    expect(screen.getByTestId('task.fields.topic')).toHaveTextContent('Billing');
    expect(screen.getByTestId('task.fields.github-org')).toHaveTextContent('acme');
    expect(screen.getByTestId('task.fields.github-repo')).toHaveTextContent('–');
    expect(screen.getByTestId('task.fields.description')).toHaveTextContent('Text');
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    expect(screen.getByTestId('task.fields.form.title')).toHaveValue('Alpha');
    // only the hub fields changed: no new task.meta
    fireEvent.change(screen.getByTestId('task.fields.form.urgency'), { target: { value: 'low' } });
    fireEvent.change(screen.getByTestId('task.fields.form.topic'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    await waitFor(() => expect(screen.queryByTestId('task.fields.form')).toBeNull());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ urgency: 'low', topic_id: null });
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // a sealed field changed: a new task.meta
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    fireEvent.change(screen.getByTestId('task.fields.form.title'), { target: { value: 'Beta' } });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    await waitFor(() => expect(screen.queryByTestId('task.fields.form')).toBeNull());
    // refusals keep the form open; cancel closes it
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    // a title longer than 120 characters (an input field drops line breaks itself)
    fireEvent.change(screen.getByTestId('task.fields.form.title'), { target: { value: 'x'.repeat(121) } });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    expect(await screen.findByTestId('task.fields.error')).toHaveTextContent('Check the fields');
    fireEvent.change(screen.getByTestId('task.fields.form.title'), { target: { value: 'Alpha' } });
    fireEvent.change(screen.getByTestId('task.fields.form.urgency'), { target: { value: 'urgent' } });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    await waitFor(() => expect(screen.getByTestId('task.fields.error')).toHaveAttribute('data-code', 'forbidden'));
    fireEvent.click(screen.getByTestId('task.fields.cancel'));
    expect(screen.queryByTestId('task.fields.form')).toBeNull();
    expect(screen.queryByTestId('task.fields.error')).toBeNull();
  });

  it('checks the unique texts of a task moved into another topic before anything is written', async () => {
    const { t } = await world();
    const OTHER = '0190f000-0000-7000-8000-000000000002';
    const KEY = '0190f000-0000-7000-8000-0000000000f1';
    const row = taskRow(t, { state: 'idle', main_session_id: null, status: 'todo' }) as TaskRow;
    const other = taskRow(t, { task_id: OTHER, topic_id: TOPIC }) as TaskRow;
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        5,
        { kind: 'topic.fields', ref: TOPIC },
        { fields: [{ id: KEY, name: 'ID', type: 'text', unique: true }] },
      ),
    ]);
    putEvents(t.store, t.wg, [
      event(t, t.wg, 2, { kind: 'task.meta', task: TASK }, { title: 'Alpha' }),
      event(t, t.wg, 3, { kind: 'task.fields', task: TASK }, { values: { [KEY]: ' k-1' }, labels: [] }),
      event(t, t.wg, 4, { kind: 'task.fields', task: OTHER }, { values: { [KEY]: 'K-1' }, labels: [] }),
    ]);
    t.client
      .on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [other], next_before: null }))
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 9 }] }))
      .on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }))
      .on(`PUT /v1/tasks/${TASK}/fields`, (body) => ({ task: { ...row, ...(body as object) } }));
    panel(t, row);
    const save = () => {
      fireEvent.change(screen.getByTestId('task.fields.form.topic'), { target: { value: TOPIC } });
      fireEvent.change(screen.getByTestId('task.fields.form.title'), { target: { value: 'Beta' } });
      fireEvent.click(screen.getByTestId('task.fields.save'));
    };
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    save();
    // another task of the target topic holds the key: refused, neither the title nor the topic written
    const error = await screen.findByTestId('task.fields.error');
    expect(error).toHaveAttribute('data-code', 'duplicate');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
    // the other task's key changed: it moves
    act(() =>
      putEvents(t.store, t.wg, [
        event(t, t.wg, 5, { kind: 'task.fields', task: OTHER }, { values: { [KEY]: 'K-2' }, labels: [] }),
      ]),
    );
    save();
    await waitFor(() => expect(screen.queryByTestId('task.fields.form')).toBeNull());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ topic_id: TOPIC });
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('writes a title over the sealed fields read at saving, and nothing while the newest task.meta is locked', async () => {
    const { t } = await world();
    const row = taskRow(t, { state: 'idle', main_session_id: null, status: 'todo' }) as TaskRow;
    t.client
      .on('POST /v1/events', () => ({ results: [{ id: 'm', scope_id: t.wg, scope_seq: 9 }] }))
      .on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
    panel(t, row);
    // the form opens before the task's sealed fields are known: every field empty
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    expect(screen.getByTestId('task.fields.form.title')).toHaveValue('');
    act(() =>
      putEvents(t.store, t.wg, [
        event(
          t,
          t.wg,
          2,
          { kind: 'task.meta', task: TASK },
          { title: 'Old', description: 'Remote', github_org: 'acme' },
        ),
      ]),
    );
    fireEvent.change(screen.getByTestId('task.fields.form.title'), { target: { value: 'New' } });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    await waitFor(() => expect(screen.queryByTestId('task.fields.form')).toBeNull());
    // the description and organisation the form never showed keep their current values
    const posted = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    expect(JSON.parse(fromUtf8(await openEvent(key, posted, b64uDecode(t.me.identity.public().sig))))).toEqual({
      title: 'New',
      description: 'Remote',
      github_org: 'acme',
      github_repo: '',
    });
    // the newest task.meta is sealed with a key this browser does not hold: nothing is written
    act(() =>
      putEvents(t.store, t.wg, [{ ...event(t, t.wg, 3, { kind: 'task.meta', task: TASK }, null), status: 'locked' }]),
    );
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    fireEvent.change(screen.getByTestId('task.fields.form.title'), { target: { value: 'Newer' } });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    const error = await screen.findByTestId('task.fields.error');
    expect(error).toHaveAttribute('data-code', 'meta_locked');
    expect(error).toHaveTextContent('sealed with a key this browser does not hold');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(screen.getByTestId('task.fields.form')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('task.fields.cancel'));
  });

  it('changes the status and reports a refused change', async () => {
    const { t } = await world();
    const row = taskRow(t, { state: 'working', status: 'inProgress', assignee_id: t.me.id }) as TaskRow;
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({
      task: { ...row, status: 'completed', state: 'closed', state_at: '2026-11-21T12:00:01.000Z' },
    }));
    panel(t, row);
    expect(screen.queryByTestId('task.start')).toBeNull();
    expect(screen.getByTestId('task.fields.person')).not.toHaveTextContent('Nobody');
    fireEvent.change(screen.getByTestId('task.fields.status'), { target: { value: 'completed' } });
    await waitFor(() => expect(t.store.getState().tasks.tasks[TASK]!.state).toBe('closed'));
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(screen.getByTestId('task.fields.status'), { target: { value: 'todo' } });
    expect(await screen.findByTestId('task.fields.status.error')).toHaveAttribute('data-code', 'forbidden');
  });

  it('starts the agent of a captured task with an editable first prompt', async () => {
    const { t } = await world();
    const row = taskRow(t, { state: 'idle', main_session_id: null, status: 'todo' }) as TaskRow;
    putEvents(t.store, t.wg, [
      event(t, t.wg, 2, { kind: 'task.meta', task: TASK }, { title: 'Alpha', description: 'Text' }),
    ]);
    let refuse = true;
    t.client
      .on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }))
      .on(`POST /v1/tasks/${TASK}/prompts`, () => {
        if (refuse) throw new HubError('unavailable', 503);
        return { session_id: 's1', scope_seq: 3 };
      })
      .on(`GET /v1/tasks/${TASK}`, () => ({ task: { ...row, main_session_id: 's1' }, sessions: [] }));
    panel(t, row);
    fireEvent.click(screen.getByTestId('task.start.open'));
    expect(screen.getByTestId('task.start.prompt')).toHaveValue('Alpha\n\nText');
    expect(explained('task.start.info')).toContain('The agent receives this text as its first prompt.');
    fireEvent.click(screen.getByTestId('task.start.cancel'));
    fireEvent.click(screen.getByTestId('task.start.open'));
    fireEvent.change(screen.getByTestId('task.start.prompt'), { target: { value: 'Do it' } });
    fireEvent.click(screen.getByTestId('task.start.submit'));
    expect(await screen.findByTestId('task.start.error')).toHaveAttribute('data-code', 'unavailable');
    refuse = false;
    fireEvent.click(screen.getByTestId('task.start.submit'));
    await waitFor(() => expect(t.store.getState().tasks.tasks[TASK]!.main_session_id).toBe('s1'));
  });

  it('shows the fields read-only to a reader', async () => {
    const { t } = await world();
    panel(t, taskRow(t, { state: 'idle', main_session_id: null }) as TaskRow, false);
    expect(screen.queryByTestId('task.fields.edit')).toBeNull();
    expect(screen.queryByTestId('task.start.open')).toBeNull();
    expect(screen.getByTestId('task.start')).toHaveTextContent('No agent works on this task yet.');
    expect(screen.queryByTestId('task.fields.status')).toBeNull();
    expect(screen.getByTestId('task.fields.status.word')).toBeInTheDocument();
    expect(screen.getByTestId('task.fields.description')).toHaveTextContent('No description yet.');
  });

  it('sets a person on a task without a topic', async () => {
    const { t } = await world();
    const row = taskRow(t, { state: 'idle', main_session_id: null, status: 'todo', topic_id: null }) as TaskRow;
    putEvents(t.store, t.wg, [event(t, t.wg, 2, { kind: 'task.meta', task: TASK }, { title: 'Alpha' })]);
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, (body) => ({ task: { ...row, ...(body as object) } }));
    panel(t, row);
    expect(screen.getByTestId('task.fields.topic')).toHaveTextContent('No topic');
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    expect(screen.getByTestId('task.fields.form.topic')).toHaveValue('');
    fireEvent.change(screen.getByTestId('task.fields.form.person'), { target: { value: t.me.id } });
    // a repository without an owner leaves the organisation alone
    fireEvent.change(screen.getByTestId('task.fields.form.github-repo'), { target: { value: 'agent' } });
    expect(screen.getByTestId('task.fields.form.github-org')).toHaveValue('');
    fireEvent.change(screen.getByTestId('task.fields.form.github-repo'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    await waitFor(() => expect(screen.queryByTestId('task.fields.form')).toBeNull());
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ assignee_id: t.me.id });
  });
});

describe('suggestions and people', () => {
  it('suggests the GitHub accounts and repositories, unique and sorted, and survives failed reads', async () => {
    const { t, research } = await world();
    putEvents(t.store, t.wg, [
      event(
        t,
        t.wg,
        5,
        { kind: 'settings.workgroup', wg: t.wg },
        {
          repositories: ['dfxswiss/agent', 'acme/web'],
          protected_branches: [],
          pr_draft_default: true,
        },
      ),
    ]);
    // the read of the chosen workgroup's settings fails: the stored list stays
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on('GET /v1/me/github-identities', () => {
      throw new HubError('unavailable', 503);
    });
    act(() =>
      t.store.update('githubIdentities', (state) => ({
        ...state,
        identities: [{ status: 'verified', account: { login: 'Zed' } }, { status: 'locked' }] as never,
      })),
    );
    mount(t, `/o/${t.org}/capture`, captureRoutes(t, [t.wg, research]));
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    const org = screen.getByTestId('tickets.capture.github-org');
    const repo = screen.getByTestId('tickets.capture.github-repo');
    const values = (input: HTMLElement) =>
      [...document.getElementById(input.getAttribute('list')!)!.querySelectorAll('option')].map((node) => node.value);
    // the chosen workgroup's stored list (its read failed), sorted
    await waitFor(() => expect(values(repo)).toEqual(['acme/web', 'dfxswiss/agent']));
    // the verified account and the repositories' owners
    expect(values(org)).toEqual(['acme', 'dfxswiss', 'Zed']);
    // the failed read is swallowed (an unhandled rejection would fail the run)
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.wg}/events`).length).toBeGreaterThan(0));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(values(repo)).toEqual(['acme/web', 'dfxswiss/agent']);
  });

  it('offers no person before the log is verified and no repository without a workgroup', async () => {
    const { t } = await world();
    const unknown = '0190f000-0000-7000-8000-0000000000ff';
    mount(t, '/x', [
      {
        path: '/x',
        element: (
          <TicketForm
            org={unknown}
            wgs={[]}
            values={EMPTY_VALUES}
            onChange={() => undefined}
            disabled={false}
            prefix="x"
          />
        ),
      },
    ]);
    expect(within(screen.getByTestId('x.person')).getAllByRole('option')).toHaveLength(1);
    expect(document.getElementById(screen.getByTestId('x.github-repo').getAttribute('list')!)!.children).toHaveLength(
      0,
    );
  });
});
