// U-WEB-task-page-columns (ADR-906 section 10; WM-08): with work management on, the tab "Details" in two columns -
// the content on the left, the detail column with the status as its first item on the right, the facts without
// what the column says already - in the width of a wide screen; the fields panel above every other tab with the status
// button; the link form that accepts a key; the full list of the children as a route of the feature.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putEvents } from '../../../src/core/store/slices/events';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { routeFeature } from '../../../src/core/work/features';
import { routes } from '../../../src/ui/screens/task/routes';
import { TaskScreen } from '../../../src/ui/screens/task/TaskScreen';
import { setSwitch, TOPIC } from '../../core/work/fixtures';
import { taskRow, taskWorld } from '../../core/tasks/world';
import { mount, TASK, verified } from '../chat-world';
import { held, named } from './kit';

const NOW = new Date('2026-11-22T12:00:00.000Z');
const OTHER = '0190f000-0000-7000-8000-00000000a0b2';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

/** The task page with work management on, on `tab`. */
async function page(tab: string, fields: Record<string, unknown> = {}) {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(NOW);
  const t = await taskWorld();
  setSwitch(t.store, true);
  const row = taskRow(t, {
    task_id: TASK,
    number: 42,
    state: 'working',
    title_event_id: 'id-1',
    status: 'inProgress',
    urgency: 'high',
    assignee_id: t.me.id,
    topic_id: TOPIC,
    issue_type: 'story',
    parent_id: null,
    epic_id: null,
    status_id: null,
    key: { topic_id: TOPIC, number: 7 },
    ...fields,
  }) as TaskRow;
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: row,
    sessions: [],
    transitions: [],
    reader: { task_id: TASK, children: { total: 0, todo: 0, inProgress: 0, completed: 0 } },
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
  t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 1_234_567, next_before: null }));
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
  t.client.on(`GET /v1/tasks/${TASK}/transitions`, () => ({
    task_id: TASK,
    workflow_id: null,
    category: 'inProgress',
    status_id: null,
    transitions: [{ transition_id: null, to_status_id: null, category: 'completed', blocked_by: [] }],
  }));
  t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({ types: [] }));
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({ topic: { listed: false, types: [] } }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
  named(t as never);
  putEvents(t.store, t.wg, [
    verified(t, 'task.meta', { title: 'Review the invoices', description: 'See SEC-7 first.' }, { seq: 1 }),
  ]);
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=${tab}`);
  await screen.findByTestId('task.screen');
  return { t, row };
}

describe('the tab Details in two columns', () => {
  it('puts the content on the left and the status and details on the right, from 1100 px of content', async () => {
    const { t } = await page('details');
    const details = screen.getByTestId('task.details');
    expect(details).toHaveAttribute('data-layout', 'columns');
    expect(details).toHaveAttribute('data-writer', 'true');
    // the whole content column (no maximum width), and the page is the size container of the two columns
    expect(screen.getByTestId('task.screen').className).not.toContain('max-w');
    expect(screen.getByTestId('task.screen').className).toContain('[container-type:inline-size]');
    expect(details.className).toContain('[@container_(min-width:1100px)]:grid-cols-[minmax(0,2fr)_minmax(280px,1fr)]');
    // the fields are the facts grid of "About this task" (the prototype's, no card "Details" of their own): the key
    // first, the workgroup after it, the ticket status (the status button) after the urgency
    const status = screen.getByTestId('task.details.status');
    const terms = within(screen.getByTestId('task.detail'))
      .getAllByRole('term')
      .map((term) => term.textContent);
    expect(terms.slice(0, 2)).toEqual(['Key', 'Workgroup']);
    expect(terms.indexOf('Status')).toBe(terms.indexOf('Urgency') + 1);
    expect(within(status).getByTestId('task.status.button')).toHaveAccessibleName('Status: Begun – change');
    expect(within(screen.getByTestId('task.details.agent-card')).getByTestId('task.state')).toBeInTheDocument();
    const content = screen.getByTestId('task.details.content');
    expect(content).toHaveAccessibleName('The task');
    // the fields panel as the content: the description, the facts, the children after them, the links - the base
    // facts' status select and person are the facts grid's own
    expect(within(content).getByTestId('task.fields.description')).toHaveTextContent('See SEC-7 first.');
    expect(within(within(content).getByTestId('task.fields')).getByTestId('task.detail')).toBeInTheDocument();
    expect(within(content).getByTestId('task.children')).toBeInTheDocument();
    expect(within(content).getByTestId('task.links')).toBeInTheDocument();
    expect(within(content).queryByTestId('task.fields.status')).toBeNull();
    expect(within(content).queryByTestId('task.fields.person')).toBeNull();
    // the right column: the cards "Agent" and "Labels" (the pull requests are the head's sub-line)
    const side = screen.getByTestId('task.details.side');
    expect(within(side).queryByTestId('task.detail')).toBeNull();
    expect(within(content).getByTestId('task.key.value')).toHaveTextContent('SEC-7');
    expect(within(side).getByTestId('task.details.agent-card')).toBeInTheDocument();
    expect(within(side).getByTestId('task.labels')).toBeInTheDocument();
    expect(screen.queryByTestId('task.details.pulls')).toBeNull();
    // the activity below the content, without the agent's state and the creator (said in the facts)
    const summary = within(content).getByTestId('task.details.summary');
    expect(within(summary).queryByTestId('task.details.agent')).toBeNull();
    expect(within(summary).queryByTestId('task.details.created-by')).toBeNull();
    expect(within(summary).queryByTestId('task.details.number')).toBeNull();
    // the heading names the task by its key
    expect(screen.getByTestId('task.title')).toHaveTextContent('SEC-7 Review the invoices');
    // the page reads its children at once; the moves only once the person reaches for the status button, so they never
    // run beside the page's own reads (06-web.md 12.2a)
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(1));
    expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(0);
    fireEvent.focus(screen.getByTestId('task.status.button'));
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/transitions`)).toHaveLength(1));
  });

  it('names the number of a task without a key once, in the facts by its handle', async () => {
    await page('details', { key: null });
    const value = within(screen.getByTestId('task.detail')).getByTestId('task.key.value');
    expect(value).toHaveTextContent('#42');
    expect(value).toHaveAttribute('data-kind', 'handle');
    const summary = screen.getByTestId('task.details.summary');
    expect(within(summary).queryByTestId('task.details.number')).toBeNull();
    // the other facts of the summary stay
    expect(within(summary).getByTestId('task.details.created')).toBeInTheDocument();
    expect(within(screen.getByTestId('task.details')).getAllByText('#42')).toHaveLength(1);
  });
});

describe('another tab', () => {
  it('shows its own content only, in the width of the page: the fields are the tab Details', async () => {
    await page('sessions');
    // the design's page frame is the same on every tab: the whole content column (06-web.md section 12.3a)
    expect(screen.getByTestId('task.screen').className).not.toContain('max-w');
    expect(screen.queryByTestId('task.fields')).toBeNull();
    expect(screen.queryByTestId('task.status.button')).toBeNull();
    expect(screen.getByTestId('sessions')).toBeInTheDocument();
  });
});

describe('the link form', () => {
  async function openForm(fields: Record<string, unknown> = {}) {
    const found = await page('details', fields);
    fireEvent.click(screen.getByTestId('task.links.open'));
    return found;
  }

  it('accepts a key, resolved through the hub, and links the task it names', async () => {
    const { t } = await openForm();
    const other = taskRow(t, { task_id: OTHER, number: 43, key: { topic_id: TOPIC, number: 8 } });
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/8`, () => ({ task_id: OTHER, current: true }));
    t.client.on(`GET /v1/tasks/${OTHER}`, () => ({ task: other, sessions: [] }));
    t.client.on('POST /v1/tasks/links', () => ({ link: {} }));
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: 'sec-8' } });
    expect(screen.getByTestId('task.links.key')).toHaveAttribute('data-state', 'resolving');
    const candidate = await screen.findByTestId('task.links.candidate');
    expect(candidate).toHaveAttribute('data-task', OTHER);
    expect(screen.queryByTestId('task.links.key')).toBeNull();
    // a key is no title: the scan of the titles does not run for it
    expect(screen.queryByTestId('task.links.searching')).toBeNull();
  });

  it('says a key of no task and of a task the reader cannot read in the same words, an ambiguous and a former key', async () => {
    const { t } = await openForm();
    const search = screen.getByTestId('task.links.search');
    fireEvent.change(search, { target: { value: 'SEC-404' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.links.key')).toHaveTextContent('SEC-404 names no task you can read.'),
    );
    // a task in a workgroup the reader does not read: the hub answers 404 as for no task
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/77`, () => {
      throw new HubError('not_found', 404);
    });
    fireEvent.change(search, { target: { value: 'SEC-77' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.links.key')).toHaveTextContent('SEC-77 names no task you can read.'),
    );
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/5`, () => ({ task_id: OTHER, current: false }));
    t.client.on(`GET /v1/tasks/${OTHER}`, () => ({ task: taskRow(t, { task_id: OTHER, number: 43 }), sessions: [] }));
    fireEvent.change(search, { target: { value: 'SEC-5' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.links.key')).toHaveTextContent('SEC-5 is a former key of this task.'),
    );
    expect(screen.getByTestId('task.links.candidate')).toHaveAttribute('data-task', OTHER);
    // the task itself: no candidate
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/7`, () => ({ task_id: TASK, current: true }));
    fireEvent.change(search, { target: { value: 'SEC-7' } });
    await waitFor(() => expect(screen.getByTestId('task.links.key')).toHaveTextContent('No task matches'));
  });
});

describe('a key typed while another resolves', () => {
  it('drops the answer to the key typed before', async () => {
    const { t } = await page('details');
    fireEvent.click(screen.getByTestId('task.links.open'));
    const slow = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/8`, () => slow.promise);
    const search = screen.getByTestId('task.links.search');
    fireEvent.change(search, { target: { value: 'SEC-8' } });
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/8`)).toHaveLength(1));
    fireEvent.change(search, { target: { value: 'SEC-404' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.links.key')).toHaveTextContent('SEC-404 names no task you can read.'),
    );
    await act(async () => slow.resolve({ task_id: OTHER, current: true }));
    expect(screen.getByTestId('task.links.key')).toHaveTextContent('SEC-404 names no task you can read.');
    expect(screen.queryByTestId('task.links.candidate')).toBeNull();
  });
});

describe('the route of the full list of the children', () => {
  it('belongs to work management', () => {
    const route = routes.find((item) => item.path === '/o/:org/t/:task/children')!;
    expect(routeFeature(route.handle)).toBe('work_management');
    expect(routeFeature(routes[0]!.handle)).toBeNull();
  });
});
