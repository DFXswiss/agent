// U-WEB-ui-tasks (ADR-455 section 5a): grouping of the dashboard's list and table – "Group by topic" in one click, the
// choice "Group by" (topic, label, status, urgency, person, a single-choice field of the topic filter), the group
// headers with name and count (the group without a value last), collapsing a group, the further pages read by the list itself,
// and the grouping kept in a saved view and applied again – in jsdom against the core test world.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { openEvent } from '../../src/core/crypto/event';
import { createI18n } from '../../src/core/i18n';
import { epochKey, ORG } from '../../src/core/log/state';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { COLLAPSED_MAX } from '../../src/core/tasks/grouping';
import { fieldColumn } from '../../src/core/tasks/table';
import { I18nProvider } from '../../src/ui/i18n';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readBack, readOn } from './reach';

const A = '0190f000-0000-7000-8000-00000000000a';
const B = '0190f000-0000-7000-8000-00000000000b';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const LABEL = '0190f000-0000-7000-8000-0000000000e1';
const PHASE = '0190f000-0000-7000-8000-0000000000f2';
const ANALYSIS = '0190f000-0000-7000-8000-0000000000f3';
const VIEW = '0190f000-0000-7000-8000-0000000000d1';
const C = '0190f000-0000-7000-8000-00000000000c';
const D = '0190f000-0000-7000-8000-00000000000d';
const OLD = '0190f000-0000-7000-8000-0000000000f4';
const KEY = '0190f000-0000-7000-8000-0000000000f5';
const STRANGER = '0190f000-0000-7000-8000-0000000000ee';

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

async function opened(t: TaskWorld, sealed: unknown): Promise<Record<string, unknown>> {
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
}

/**
 * Ada's org: task A in topic "Security" with the label and the phase "Analyse", task B without them; with `more` a
 * further page of the list, answered only once `hold` resolves (when given).
 */
async function world(more = false, hold?: Promise<void>) {
  const t = await taskWorld();
  t.store.update('me', (me) => ({
    ...me,
    profile: { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] },
  }));
  const rowA = taskRow(t, {
    task_id: A,
    number: 1,
    topic_id: TOPIC,
    status: 'todo',
    urgency: 'high',
    assignee_id: t.me.id,
    main_session_id: null,
  }) as TaskRow;
  // B: a label nobody defined, a person not in the directory, an option no field has; C: no values; D: values not
  // read yet
  const rowB = taskRow(t, {
    task_id: B,
    number: 2,
    status: 'completed',
    assignee_id: STRANGER,
    main_session_id: null,
  }) as TaskRow;
  const rowC = taskRow(t, { task_id: C, number: 3, status: 'todo', main_session_id: null }) as TaskRow;
  const rowD = taskRow(t, { task_id: D, number: 4, status: 'todo', main_session_id: null }) as TaskRow;
  putEvents(t.store, t.org, [
    event(t, t.org, { kind: 'org.profile' }, { name: 'Acme' }),
    event(t, t.org, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
    event(t, t.org, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
    event(t, t.org, { kind: 'topic.profile', ref: TOPIC }, { name: 'Security' }),
    event(
      t,
      t.org,
      { kind: 'topic.fields', ref: TOPIC },
      {
        fields: [
          { id: PHASE, name: 'Phase', type: 'single', options: [{ id: ANALYSIS, label: 'Analyse' }] },
          { id: OLD, name: 'Old phase', type: 'single', options: [], archived: true },
          { id: KEY, name: 'Key', type: 'text' },
        ],
      },
    ),
    event(t, t.org, { kind: 'label.profile', ref: LABEL }, { name: 'Backend', color: 'blue' }),
    event(
      t,
      t.org,
      { kind: 'view.profile', ref: VIEW },
      {
        name: 'Grouped',
        shared: false,
        mode: 'table',
        filters: {},
        columns: ['title'],
        sort: { column: 'activity', direction: 'desc' },
        group_by: 'status',
        collapsed: ['completed'],
      },
    ),
  ]);
  putEvents(t.store, t.wg, [
    event(t, t.wg, { kind: 'task.meta', task: A }, { title: 'Rotate keys' }),
    event(t, t.wg, { kind: 'task.meta', task: B }, { title: 'Audit logs' }),
    event(t, t.wg, { kind: 'task.meta', task: C }, { title: 'Clean up' }),
    event(t, t.wg, { kind: 'task.meta', task: D }, { title: 'Dust off' }),
    event(t, t.wg, { kind: 'task.fields', task: A }, { values: { [PHASE]: ANALYSIS }, labels: [LABEL] }),
    event(
      t,
      t.wg,
      { kind: 'task.fields', task: B },
      { values: { [PHASE]: '1c4c7665-5c3e-7485-8ad6-a98ac427d3c2' }, labels: ['0190f000-0000-7000-8000-0000000000e9'] },
    ),
    event(t, t.wg, { kind: 'task.fields', task: C }, { values: {}, labels: [] }),
  ]);
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, async (_body, target) => {
    if (target.includes('before=') && hold !== undefined) await hold;
    return {
      tasks: target.includes(`topic=${TOPIC}`)
        ? [rowA, rowB, rowC]
        : target.includes('before=')
          ? []
          : [rowA, rowB, rowC, rowD],
      next_before: more && !target.includes('before=') ? 'c1' : null,
    };
  });
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
    by_status: { todo: 1, inProgress: 0, completed: 1 },
    by_urgency: { low: 0, normal: 1, high: 1, urgent: 0 },
    by_overview: { working: 0, waiting: 0, no_agent: 2 },
    total: 2,
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  // the workgroup's task.fields pages never answer here: D's values stay unknown (not read to the start)
  t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) =>
    target.includes('kinds=task.fields') && !target.includes('task=')
      ? new Promise(() => undefined)
      : { events: [], next_before: null },
  );
  let written = 0;
  t.client.on('POST /v1/events', async (body) => {
    written += 1;
    const sealed = (body as { events: { event: { header: Record<string, unknown> } }[] }).events[0]!.event;
    putEvents(t.store, t.org, [
      { ...event(t, t.org, sealed.header, await opened(t, sealed)), scopeSeq: 500 + written },
    ]);
    return { results: [{ id: 'x', scope_id: t.org, scope_seq: 500 + written }] };
  });
  return t;
}

function mount(t: TaskWorld) {
  const router = createMemoryRouter([{ path: '/o/:org/tasks/all', element: <OverviewScreen /> }], {
    initialEntries: [`/o/${t.org}/tasks/all?filters=1`],
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const headers = () => screen.getAllByTestId('tasks.group.header').map((item) => item.textContent);
const titles = () => screen.getAllByTestId('tasks.row.title').map((item) => item.textContent);
const header = (group: string) =>
  screen.getAllByTestId('tasks.group.header').find((item) => item.getAttribute('data-group') === group)!;

describe('grouping the dashboard (ADR-455 section 5a)', () => {
  it('groups the list by topic in one click and by every other grouping, and collapses a group', async () => {
    const t = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(4));
    expect(screen.queryByTestId('tasks.groups')).toBeNull();
    const topic = screen.getByTestId('tasks.group.topic');
    fireEvent.click(topic);
    expect(topic).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(headers()).toEqual(['▾Security (1)', '▾No topic (3)']));
    // collapsing a group hides its rows; a second click shows them again
    fireEvent.click(header('none'));
    expect(header('none')).toHaveAttribute('aria-expanded', 'false');
    expect(titles()).toEqual(['Rotate keys']);
    fireEvent.click(header('none'));
    expect(titles()).toHaveLength(4);
    expect(titles()[0]).toBe('Rotate keys');
    const by = screen.getByTestId('tasks.group.by');
    const choose = async (value: string, expected: string[]) => {
      fireEvent.change(by, { target: { value } });
      await waitFor(() => expect(headers()).toEqual(expected));
    };
    // a label nobody defined and a person not in the directory keep their groups under a placeholder name; a task
    // whose values are not read yet is in no group of a value, not in "No label"
    await choose('labels', ['▾Backend (1)', '▾Label (1)', '▾No label (1)', '▾Loading … (1)']);
    await choose('status', ['▾To do (3)', '▾Completed (1)']);
    await choose('urgency', ['▾High (1)', '▾Normal (3)']);
    await choose('assignee', ['▾Ada (1)', '▾Name not known yet (1)', '▾No person (2)']);
    // no single-choice field without a topic filter; an archived one or a text field never groups
    expect(within(by).queryByText('Phase')).toBeNull();
    fireEvent.change(screen.getByTestId('tickets.filter.topic'), { target: { value: TOPIC } });
    await waitFor(() => expect(within(by).getByText('Phase')).toBeInTheDocument());
    expect(within(by).queryByText('Old phase')).toBeNull();
    expect(within(by).queryByText('Key')).toBeNull();
    // an option the field does not have is named as unknown; a task without a value is in "No value"
    await choose(fieldColumn(PHASE), ['▾Analyse (1)', '▾Unknown option (1)', '▾No value (1)']);
    // the topic filter cleared: the field no longer applies, so nothing is grouped
    fireEvent.change(screen.getByTestId('tickets.filter.topic'), { target: { value: '' } });
    await waitFor(() => expect(screen.queryByTestId('tasks.groups')).toBeNull());
    expect(by).toHaveValue('');
    // "Group by topic" again, then off with a second click
    fireEvent.click(topic);
    await waitFor(() => expect(headers()).toEqual(['▾Security (1)', '▾No topic (3)']));
    fireEvent.click(topic);
    await waitFor(() => expect(screen.queryByTestId('tasks.groups')).toBeNull());
    await choose('status', ['▾To do (3)', '▾Completed (1)']);
    fireEvent.change(by, { target: { value: '' } });
    await waitFor(() => expect(screen.queryByTestId('tasks.groups')).toBeNull());
  });

  it('puts a task whose values are locked into "Locked", apart from those not read yet, and never stores it', async () => {
    const t = await world();
    putEvents(t.store, t.wg, [
      { ...event(t, t.wg, { kind: 'task.fields', task: C }, null), status: 'locked', code: 'key_missing' },
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(4));
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'labels' } });
    // after the groups of a value and "No label": the locked task, then the one not read yet
    await waitFor(() => expect(headers()).toEqual(['▾Backend (1)', '▾Label (1)', '▾Locked (1)', '▾Loading … (1)']));
    expect(header('locked')).toBeInTheDocument();
    // collapsed for the moment, but a saved view keeps no such group
    fireEvent.click(header('locked'));
    fireEvent.click(header('unknown'));
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Labels' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    const sealed = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const body = await opened(t, sealed);
    expect(body).toMatchObject({ group_by: 'labels' });
    expect(body.collapsed ?? []).toEqual([]);
  });

  it('groups 250 loaded tasks of the list: counts over all of them, a window of 200 rendered at a time', async () => {
    const t = await world();
    const many = Array.from(
      { length: 250 },
      (_, index) =>
        taskRow(t, {
          task_id: `0190f000-0000-7000-8000-${(0x800 + index).toString(16).padStart(12, '0')}`,
          number: index + 1,
          status: index < 220 ? 'todo' : 'completed',
          main_session_id: null,
        }) as TaskRow,
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: many, next_before: null }));
    mount(t);
    // the plain list is the windowed list (its own window of rows)
    await waitFor(() => expect(screen.getAllByTestId('tasks.row').length).toBeGreaterThan(0));
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'status' } });
    // the headers are those of the rows in the document, with the count of the whole group
    await waitFor(() => expect(headers()).toEqual(['▾To do (220)']));
    const drawn = () => screen.getAllByTestId('tasks.row').length;
    expect(drawn()).toBe(100);
    // the window moves as the reader scrolls and never holds more than 200 rows
    readOn('tasks.groups.rows');
    readOn('tasks.groups.rows');
    expect(drawn()).toBe(200);
    expect(headers()).toEqual(['▾To do (220)']);
    readOn('tasks.groups.rows');
    expect(drawn()).toBe(200);
    // the last rows of "To do" and the 30 of "Completed"
    expect(headers()).toEqual(['▾To do (220)', '▾Completed (30)']);
    expect(screen.queryByTestId('tasks.groups.rows.older')).toBeNull();
    readBack('tasks.groups.rows');
    expect(drawn()).toBe(200);
    // a collapsed group renders none of its rows, so the rest of the other group fits
    fireEvent.click(header('todo'));
    await waitFor(() => expect(drawn()).toBe(30));
    expect(headers()).toEqual(['▸To do (220)', '▾Completed (30)']);
    expect(screen.queryByTestId('tasks.groups.rows.older')).toBeNull();
  });

  it('reads the further pages of a grouped list by itself, one at a time', async () => {
    // the next page answers only when the test lets it: meanwhile no second one is asked for
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const t = await world(true, held);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(4));
    const further = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).filter((call) => call.target.includes('before=c1'));
    expect(further()).toHaveLength(0);
    fireEvent.click(screen.getByTestId('tasks.group.topic'));
    await waitFor(() => expect(further()).toHaveLength(1));
    expect(screen.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'true');
    await act(async () => release());
    await waitFor(() => expect(screen.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'false'));
    expect(further()).toHaveLength(1);
    expect(screen.queryByTestId('tasks.groups.rows.older')).toBeNull();
    expect(titles()).toHaveLength(4);
  });

  it('has no end to read on at while every group is collapsed, in the list and in the table', async () => {
    // the further page never answers here: the list has one more to read all along
    const t = await world(true, new Promise(() => undefined));
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(4));
    fireEvent.click(screen.getByTestId('tasks.group.topic'));
    await waitFor(() => expect(headers()).toEqual(['▾Security (1)', '▾No topic (3)']));
    expect(screen.getByTestId('tasks.groups.rows.older')).toBeInTheDocument();
    fireEvent.click(header(TOPIC));
    expect(screen.getByTestId('tasks.groups.rows.older')).toBeInTheDocument();
    fireEvent.click(header('none'));
    expect(headers()).toEqual(['▸Security (1)', '▸No topic (3)']);
    expect(screen.queryByTestId('tasks.groups.rows.older')).toBeNull();
    fireEvent.click(header('none'));
    expect(screen.getByTestId('tasks.groups.rows.older')).toBeInTheDocument();
    // the saved view: a table grouped by status with "Completed" collapsed
    fireEvent.click(screen.getAllByTestId('views.option').find((node) => node.getAttribute('data-view') === VIEW)!);
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(3));
    expect(screen.getByTestId('table.rows.older')).toBeInTheDocument();
    fireEvent.click(header('todo'));
    expect(headers()).toEqual(['▸To do (3)', '▸Completed (1)']);
    expect(screen.queryByTestId('table.rows.older')).toBeNull();
    fireEvent.click(header('todo'));
    expect(screen.getByTestId('table.rows.older')).toBeInTheDocument();
  });

  it('keeps the head of a table group with the focus while the window moves past its rows', async () => {
    const t = await world();
    const many = Array.from(
      { length: 250 },
      (_, index) =>
        taskRow(t, {
          task_id: `0190f000-0000-7000-8000-${(0x800 + index).toString(16).padStart(12, '0')}`,
          number: index + 1,
          status: index < 20 ? 'todo' : 'completed',
          main_session_id: null,
        }) as TaskRow,
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: many, next_before: null }));
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row').length).toBeGreaterThan(0));
    fireEvent.click(screen.getAllByTestId('views.option').find((node) => node.getAttribute('data-view') === VIEW)!);
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(20));
    fireEvent.click(header('completed'));
    act(() => header('todo').focus());
    while (screen.queryByTestId('table.rows.older') !== null) readOn('table.rows');
    // the rows of "To do" are above the window now: its head stands without them as long as it has the focus
    const rows = (group: string) =>
      document.querySelectorAll(`[data-testid="table.group"][data-group="${group}"] [data-testid="table.row"]`);
    expect(headers()).toEqual(['▾To do (20)', '▾Completed (230)']);
    expect(rows('todo')).toHaveLength(0);
    expect(rows('completed')).toHaveLength(200);
    expect(header('todo')).toHaveFocus();
    act(() => header('todo').blur());
    expect(headers()).toEqual(['▾Completed (230)']);
  });

  it("reads the tasks' values only for a grouping by labels or a field, never for the built-in groupings", async () => {
    const t = await world();
    const valueReads = () =>
      t.client.of(`GET /v1/scopes/${t.wg}/events`).filter((call) => call.target.includes('kinds=task.fields'));
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(4));
    expect(valueReads()).toHaveLength(0);
    // topic, status, urgency and person group by the row itself
    for (const by of ['topic', 'status', 'urgency', 'assignee']) {
      fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: by } });
      await waitFor(() => expect(screen.getByTestId('tasks.groups')).toHaveAttribute('data-group-by', by));
    }
    await act(async () => undefined);
    expect(valueReads()).toHaveLength(0);
    // labels: their values are read
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'labels' } });
    await waitFor(() => expect(valueReads().length).toBeGreaterThan(0));
  });

  it('says that at most 200 groups collapse and refuses one more until a group is expanded', async () => {
    const t = await world();
    const FULL = '0190f000-0000-7000-8000-0000000000d2';
    // 199 groups of other options plus "Completed": the bound of a view's collapsed groups
    const others = Array.from(
      { length: COLLAPSED_MAX - 1 },
      (_, n) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`,
    );
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'view.profile', ref: FULL },
        {
          name: 'Full',
          shared: false,
          mode: 'list',
          filters: {},
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
          group_by: 'status',
          collapsed: ['completed', ...others],
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(4));
    expect(screen.queryByTestId('tasks.group.collapsed-max')).toBeNull();
    fireEvent.click(screen.getAllByTestId('views.option').find((node) => node.getAttribute('data-view') === FULL)!);
    await waitFor(() => expect(header('completed')).toHaveAttribute('aria-expanded', 'false'));
    // the message names the bound as a formatted number
    expect(screen.getByTestId('tasks.group.collapsed-max').textContent).toBe(
      'At most 200 groups can be collapsed. Expand one to collapse another.',
    );
    // one more collapse is refused: "To do" stays open
    fireEvent.click(header('todo'));
    expect(header('todo')).toHaveAttribute('aria-expanded', 'true');
    // a group expanded: below the bound again, the message is gone and a collapse is taken
    fireEvent.click(header('completed'));
    await waitFor(() => expect(screen.queryByTestId('tasks.group.collapsed-max')).toBeNull());
    fireEvent.click(header('todo'));
    expect(header('todo')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('tasks.group.collapsed-max')).toBeInTheDocument();
  });

  it('groups the table, keeps the grouping in a saved view and applies it again', async () => {
    const t = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(4));
    // the saved view: a table grouped by status with "Completed" collapsed
    fireEvent.click(screen.getAllByTestId('views.option').find((node) => node.getAttribute('data-view') === VIEW)!);
    expect(screen.getByTestId('tasks.dashboard')).toHaveAttribute('data-mode', 'table');
    expect(screen.getByTestId('tasks.group.by')).toHaveValue('status');
    await waitFor(() =>
      expect(screen.getAllByTestId('table.group').map((item) => item.getAttribute('data-group'))).toEqual([
        'todo',
        'completed',
      ]),
    );
    expect(header('completed')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getAllByTestId('table.row')).toHaveLength(3);
    fireEvent.click(header('completed'));
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(4));
    fireEvent.click(header('todo'));
    expect(screen.getAllByTestId('table.row').map((item) => item.getAttribute('data-task'))).toEqual([B]);
    // saved again: the grouping and the collapsed group
    fireEvent.click(screen.getByTestId('views.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    const sealed = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    expect(await opened(t, sealed)).toMatchObject({ group_by: 'status', collapsed: ['todo'] });
    // without a grouping the table is one body again
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: '' } });
    await waitFor(() => expect(screen.queryByTestId('table.group')).toBeNull());
    expect(screen.getAllByTestId('table.row')).toHaveLength(4);
  });
});
