// The task tab "Details" (06-web.md section 5.2b) in jsdom against the core task world: its registration as the first
// tab and the default (ADR-105 addendum of 2026-12-02), the sub-line of the head (three pull requests by number, the
// rest counted), `?tab=details` on the task page with every field of the
// summary, the fields panel shown once (not again below the header), the linked pull requests, the charges total (shown, left out when the hub
// refuses it, a failure), the state of the agent from the task's attention record and its live frames, writers with
// "Edit" against readers without, the link of the task list, German, and the guards (no row yet, unknown names). The
// Playwright specs (`e2e/devices/tickets.spec.ts`, `e2e/volume/task-tabs.spec.ts`) run it against the hub.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useParams } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { applyFrame, frameHandlers } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { loadQuery } from '../../src/core/pulls/links';
import { taskPreview } from '../../src/core/pulls/queries';
import { setQueue } from '../../src/core/store/slices/jobs';
import { type AttentionRow, HUB_NEXT, putAttention } from '../../src/core/store/slices/attention';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { taskTabs } from '../../src/ui/registries/task-tabs';
import { useDraft } from '../../src/ui/screens/task/TaskFields';
import { SHOWN_PULLS, TaskSubLine } from '../../src/ui/screens/task/TaskHeadLine';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { durationLabel } from '../../src/ui/screens/tasks/TaskItem';
import { TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { tab } from '../../src/ui/task-tabs/details';
import { DetailsTab } from '../../src/ui/task-tabs/details/DetailsTab';
import { record as attentionRecord } from '../core/attention/rows';
import { consumptionBody } from '../core/consumption/world';
import { T0 } from '../core/log/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { mount, TASK, verified } from './chat-world';
import { names } from './org-world';

afterEach(() => vi.useRealTimers());

const PAGE = '/o/:org/t/:task';
/** The agent's state is the one state of the start page's card (`attention.state.*`): the tests read the words from
 * the catalog, so a new wording of the start page needs no change here. */
const EN = createI18n('en');
/** The org's job queue after a finished catch-up: a missing key is then "being unlocked" (ADR-058 section 2). */
const SETTLED = { running: null, waiting: 0, last: { name: 'catch-up', ok: true, code: null, at: T0 } };
const PR = { repo: 'Org/App', number: 7 };

/** The task's attention record (`attention_row`) with the hub's state word of its category and reason. */
const record = (overrides: Partial<AttentionRow> = {}): AttentionRow =>
  attentionRecord(TASK, {
    category: 'working',
    reason: 'working',
    ref_kind: null,
    ref_id: null,
    since: '2026-11-21T12:00:01.000Z',
    updated_at: '2026-11-21T12:00:01.000Z',
    ...overrides,
  });

interface Options {
  readonly task?: Partial<TaskRow>;
  /** The `attention` of `GET /v1/tasks/{task}` (`undefined`: an older hub without it). */
  readonly attention?: unknown;
  /** The answer to `GET /v1/tasks/{task}/charges` (a function that throws refuses). */
  readonly charges?: () => unknown;
  /** The answer to `GET /v1/tasks/{task}/consumption` (a function that throws refuses; ADR-477). */
  readonly consumption?: () => unknown;
  readonly locale?: 'en' | 'de';
  readonly search?: string;
  /** Open the page while the workgroup's key is missing. */
  readonly locked?: boolean;
}

/** The task page of a task with a title, a named owner and workgroup and one linked pull request. */
async function detailsPage(options: Options = {}) {
  const t = await taskWorld();
  const row = taskRow(t, {
    number: 42,
    state: 'working',
    title_event_id: 'id-1',
    created_at: '2026-11-20T09:15:00.000Z',
    last_activity_at: '2026-11-21T10:30:00.000Z',
    state_at: '2026-11-21T08:00:00.000Z',
    status: 'inProgress',
    urgency: 'high',
    assignee_id: t.me.id,
    ...options.task,
  }) as TaskRow;
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: row,
    sessions: [],
    transitions: [],
    ...(options.attention === undefined ? {} : { attention: options.attention }),
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  // a hub with the link routes (an older one answers 404, and the panel reads the task to tell: ADR-455 section 9)
  t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
  t.client.on(
    `GET /v1/tasks/${TASK}/charges`,
    options.charges ?? (() => ({ sessions: [], total_micro_usd: 1_234_567, next_before: null })),
  );
  t.client.on(`GET /v1/tasks/${TASK}/consumption`, options.consumption ?? (() => consumptionBody(TASK)));
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, async () => ({
    items: [await sealedRow(t, { task: TASK, ref: PR, linkedBy: t.me.id })],
    next_cursor: null,
  }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
  names(t as never, { [t.me.id]: 'Ada Lovelace' }, { [t.wg]: 'Research' });
  putEvents(t.store, t.wg, [
    verified(
      t,
      'task.meta',
      { title: 'Review the invoices', description: 'Check the totals.', github_org: 'acme', github_repo: 'acme/web' },
      { seq: 1 },
    ),
  ]);
  // without the workgroup's key (ADR-058 section 2): `unlock()` gives it back
  const keys = t.store.getState().orgs.byId[t.org]!.keys;
  const setKeys = (value: typeof keys) =>
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: value } },
    }));
  if (options.locked) {
    setKeys(new Map());
    setQueue(t.store, t.org, SETTLED);
  }
  const unlock = () => act(() => setKeys(keys));
  const search = options.search ?? '?tab=details';
  const mounted = mount(t, [{ path: PAGE, element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}${search}`, options.locale);
  await screen.findByTestId('task.screen');
  return { t, row, unlock, ...mounted };
}

const field = (id: string) => screen.getByTestId(`task.details.${id}`);

describe('the sub-line of the head', () => {
  /** The sub-line alone for a task with `count` pull requests at a glance. */
  async function subLine(count: number) {
    const t = await taskWorld();
    const row = taskRow(t, { number: 42 }) as TaskRow;
    const glance = Array.from({ length: count }, (_, index) => ({ repo: 'Org/App', number: index + 1 }));
    mount(t, [{ path: '/', element: <TaskSubLine row={row} workgroup="Research" glance={glance} /> }], '/');
    return t;
  }

  it('names up to three pull requests by number and leads to the rest with one link without a number', async () => {
    const t = await subLine(5);
    const line = screen.getByTestId('task.subline');
    const pulls = within(line).getAllByTestId('task.subline.pull');
    expect(SHOWN_PULLS).toBe(3);
    expect(pulls.map((pull) => pull.textContent)).toEqual(['#1', '#2', '#3']);
    expect(line).toHaveTextContent('#42·Research·#1,#2,#3,…');
    const more = within(line).getByTestId('task.subline.more');
    // its name says of what, without a number
    expect(more).toHaveAccessibleName('Show all pull requests');
    expect(more).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=pulls`);
  });

  it('names every pull request without a count when there are three or fewer', async () => {
    await subLine(2);
    const line = screen.getByTestId('task.subline');
    expect(line).toHaveTextContent('#42·Research·#1,#2');
    expect(within(line).queryByTestId('task.subline.more')).toBeNull();
  });

  it('names no number of the rest, also where the hub answers a total: it would be computed here', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { number: 42 }) as TaskRow;
    const items = await Promise.all(
      [1, 2, 3, 4].map((number) => sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number }, linkedBy: t.me.id })),
    );
    let answer: Record<string, unknown> = { items, next_cursor: 'c', total: 10_001 };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => answer);
    const shown = async () => {
      cleanup();
      await loadQuery(t.context, t.org, t.wg, taskPreview(row.task_id));
      mount(t, [{ path: '/', element: <TaskSubLine row={row} workgroup="Research" glance={null} /> }], '/');
      return screen.queryByTestId('task.subline.more');
    };
    // more than three are read, or the hub has a further page: the way to them stands without a number
    for (const next of [answer, { items, next_cursor: null }, { items: items.slice(0, 2), next_cursor: 'c' }]) {
      answer = next;
      expect(await shown()).toHaveTextContent(/^…$/);
      expect(screen.getByTestId('task.subline.more').getAttribute('aria-label')).not.toMatch(/\d/);
    }
    answer = { items: items.slice(0, 2), next_cursor: null };
    expect(await shown()).toBeNull();
  });

  it('says "no pull request" when the glance has none', async () => {
    await subLine(0);
    expect(screen.getByTestId('task.subline.none')).toHaveTextContent('no pull request');
    expect(screen.queryByTestId('task.subline.pull')).toBeNull();
  });
});

describe('registration', () => {
  it('registers "Details" first, the default of the plain link, before "Claude Code" and "Chat" (ADR-105 addendum)', () => {
    expect(tab).toMatchObject({ id: 'details', labelKey: 'task.tab.details', Component: DetailsTab });
    expect(
      taskTabs()
        .map((entry) => entry.id)
        .slice(0, 4),
    ).toEqual(['details', 'terminal', 'chat', 'sessions']);
  });
});

describe('the tab Details', () => {
  it('opens with ?tab=details and shows every field of the task', async () => {
    const { t, router } = await detailsPage({ attention: record() });
    expect(router.state.location.search).toBe('?tab=details');
    expect(screen.getByTestId('task.tabs.details')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('task.tabs.details')).toHaveTextContent('Details');
    // the light page with the header, not the dark page of the protocol
    expect(screen.getByTestId('task.screen')).not.toHaveAttribute('data-layout');
    const summary = screen.getByTestId('task.details.summary');
    // the design's card "Activity"; the card "About this task" is the fields panel beside it
    expect(within(summary).getByRole('heading', { name: 'Activity' })).toBeInTheDocument();
    expect(summary).toHaveAccessibleName('Activity');
    expect(screen.getByTestId('task.fields')).toHaveAccessibleName('About this task');
    // number, title and workgroup are the page's head (the design's sub-line), not repeated in the card
    expect(screen.getByTestId('task.title')).toHaveTextContent('Review the invoices');
    expect(screen.getByTestId('task.subline')).toHaveTextContent('#42·Research');
    expect(screen.queryByTestId('task.details.number')).toBeNull();
    expect(field('created-by')).toHaveTextContent('Ada Lovelace');
    // relative times with the exact local time on demand, never milliseconds (calm pages C7)
    const created = field('created').querySelector('time')!;
    expect(created).toHaveAttribute('dateTime', '2026-11-20T09:15:00.000Z');
    expect(screen.getByTestId('task.details.created.time')).toHaveAttribute('data-variant', 'relative');
    // the last change is the later of the last activity and the last state change
    const changed = screen.getByTestId('task.details.changed.time');
    expect(field('changed').querySelector('time')).toHaveAttribute('dateTime', '2026-11-21T10:30:00.000Z');
    expect(changed).toHaveAttribute('data-variant', 'relative');
    for (const id of ['created', 'changed']) expect(field(id).textContent).not.toMatch(/\d{1,2}:\d{2}:\d{2}[.,]\d{3}/);
    fireEvent.click(screen.getByTestId('task.details.changed.time.toggle'));
    expect(screen.getByTestId('task.details.changed.time.exact').textContent).toMatch(/\d/);
    expect(screen.getByTestId('task.details.changed.time.exact').textContent).not.toMatch(/:\d{2}[.,]\d{3}/);
    // the agent's state comes with the task's read (`attention`), once, in the card "Agent"
    await waitFor(() => expect(field('agent')).toHaveAttribute('data-state', 'working'));
    expect(field('agent')).toHaveTextContent(EN.t('attention.state.working'));
    expect(within(screen.getByTestId('task.details.agent-card')).getByTestId('task.state')).toBe(
      screen.getByTestId('task.state'),
    );
    expect(screen.getAllByTestId('task.details.agent')).toHaveLength(1);
    // the charges total links the tab Costs
    const charges = await screen.findByTestId('task.details.charges.link');
    expect(charges).toHaveTextContent('$1.23');
    expect(charges).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=charges`);
    expect(field('charges')).toHaveAttribute('data-state', 'ready');
    // labels: every value has its term
    const terms = within(summary)
      .getAllByRole('term')
      .map((node) => node.textContent);
    expect(terms).toEqual(['Created by', 'Created', 'Last change', 'Runtime', 'Costs', 'Consumption']);
    // what the task consumed at one glance, a link to the tab Consumption (ADR-477): the design's figure, its tokens,
    // and quiet below it the core time, the memory peak and the sessions
    const glance = await screen.findByTestId('task.details.consumption.link');
    expect(glance).toHaveTextContent(/^6,500 tokens$/);
    expect(screen.getByTestId('task.details.consumption.quiet')).toHaveTextContent(
      /^1 min 30 s core time · 4\.0 KiB peak · 2 sessions$/,
    );
    expect(screen.getByTestId('task.details.consumption.quiet')).toHaveClass('font-mono');
    expect(glance).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=consumption`);
    // the ticket fields of the panel, exactly once on the page (not repeated below the header)
    expect(screen.getAllByTestId('task.fields')).toHaveLength(1);
    expect(within(screen.getByTestId('task.details')).getByTestId('task.fields')).toBeInTheDocument();
    expect(screen.getByTestId('task.fields.status')).toHaveValue('inProgress');
    expect(screen.getByTestId('task.fields.urgency')).toHaveTextContent('High');
    expect(screen.getByTestId('task.fields.person')).toHaveTextContent('Ada Lovelace');
    expect(screen.getByTestId('task.fields.github-org')).toHaveTextContent('acme');
    expect(screen.getByTestId('task.fields.github-repo')).toHaveTextContent('acme/web');
    expect(screen.getByTestId('task.fields.description')).toHaveTextContent('Check the totals.');
    // the linked pull requests are the head's sub-line and the tab "Pull requests" (ADR-642): no way of its own here
    expect(screen.queryByTestId('task.details.pulls')).toBeNull();
    expect(screen.queryByTestId('pulls.item')).toBeNull();
  });

  it('reads the costs again when the task changes its state and after a reconnect', async () => {
    const { t } = await detailsPage();
    const reads = () => t.client.of(`GET /v1/tasks/${TASK}/charges`).length;
    await screen.findByTestId('task.details.charges.link');
    expect(reads()).toBe(1);
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({
      sessions: [],
      total_micro_usd: 3_000_000,
      next_before: null,
    }));
    // a change of the row that is no change of state reads nothing
    act(() =>
      putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, last_activity_at: '2026-11-21T11:00:00.000Z' }]),
    );
    expect(reads()).toBe(1);
    act(() =>
      putTasks(t.store, [
        { ...t.store.getState().tasks.tasks[TASK]!, state: 'idle', state_at: '2026-11-21T11:00:01.000Z' },
      ]),
    );
    await waitFor(() => expect(screen.getByTestId('task.details.charges.link')).toHaveTextContent('$3.00'));
    expect(reads()).toBe(2);
    // a resync of the live channel (frames may have been lost) reads again
    act(() => applyFrame(t.store, 'resync', {}, 0, frameHandlers()));
    await waitFor(() => expect(reads()).toBe(3));
    // a failed re-read shows its failure: the total of an earlier read is not shown as current (owner rule 2026-12-10)
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => applyFrame(t.store, 'resync', {}, 0, frameHandlers()));
    await waitFor(() => expect(reads()).toBe(4));
    await waitFor(() => expect(within(field('charges')).getByRole('alert')).toBeVisible());
    expect(screen.queryByTestId('task.details.charges.link')).toBeNull();
  });

  it('shows the tab with the "being unlocked" line above it while the key of the workgroup is missing', async () => {
    const { t, router, unlock } = await detailsPage({ locked: true });
    const links = () => t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`).length;
    // one status line above the tab (the dead-end variant: in this world nobody else holds the key); the sealed pull
    // requests are not read on this tab (they are the tab "Pull requests")
    const lines = screen.getAllByRole('status').filter((node) => node.dataset.testid === 'unlocking');
    expect(lines).toHaveLength(1);
    expect(lines[0]).toHaveAttribute('data-status', 'lost');
    expect(lines[0]!.compareDocumentPosition(field('created')) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);
    expect(links()).toBe(0);
    // the metadata stays: creation, agent, fields of the hub
    expect(field('created')).toBeInTheDocument();
    expect(screen.getByTestId('task.fields.status')).toHaveValue('inProgress');
    // the key arrives: the line is gone, still no list of the pull requests here
    unlock();
    expect(screen.queryByTestId('unlocking')).toBeNull();
    expect(screen.queryByTestId('pulls.item')).toBeNull();
    expect(links()).toBe(0);
    // another tab waits for the key instead of its content
    act(() =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
      })),
    );
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=sessions`));
    expect(screen.getByTestId('unlocking')).toBeInTheDocument();
    expect(screen.queryByTestId('sessions')).toBeNull();
  });

  it('lets a writer edit with the existing form and shows everything read-only to a reader', async () => {
    const { t, row } = await detailsPage();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, (body) => ({ task: { ...row, ...(body as object) } }));
    expect(screen.getByTestId('task.details')).toHaveAttribute('data-writer', 'true');
    expect(screen.getByTestId('task.fields.status')).toBeEnabled();
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    expect(screen.getByTestId('task.fields.form.title')).toHaveValue('Review the invoices');
    fireEvent.change(screen.getByTestId('task.fields.form.urgency'), { target: { value: 'urgent' } });
    fireEvent.click(screen.getByTestId('task.fields.save'));
    await waitFor(() => expect(screen.queryByTestId('task.fields.form')).toBeNull());
    // the same request as the panel always sent: no write path of its own
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`).map((call) => call.body)).toEqual([{ urgency: 'urgent' }]);
    // the same page for a reader
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'reader' })));
    expect(screen.getByTestId('task.details')).toHaveAttribute('data-writer', 'false');
    expect(screen.queryByTestId('task.fields.edit')).toBeNull();
    // a reader reads the ticket status as its word: no select, no task menu
    expect(screen.queryByTestId('task.fields.status')).toBeNull();
    expect(screen.getByTestId('task.fields.status.word')).toHaveTextContent('Begun');
    expect(screen.queryByTestId('task.menu')).toBeNull();
    // a reader still sees every field
    expect(field('created-by')).toHaveTextContent('Ada Lovelace');
    expect(screen.getByTestId('task.title')).toHaveTextContent('Review the invoices');
    expect(screen.getByTestId('task.fields.description')).toHaveTextContent('Check the totals.');
  });

  it('keeps an open edit form and a typed "Start agent" prompt across a switch to another tab and back', async () => {
    const { t, router } = await detailsPage({ task: { main_session_id: null, state: 'idle' } });
    // on the tab Details: open the edit form and type
    fireEvent.click(screen.getByTestId('task.fields.edit'));
    fireEvent.change(screen.getByTestId('task.fields.form.title'), { target: { value: 'Review all invoices' } });
    fireEvent.click(screen.getByTestId('task.start.open'));
    fireEvent.change(screen.getByTestId('task.start.prompt'), { target: { value: 'Start with October' } });
    // another tab shows its own content only (the DFX Work design): no fields panel there
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=chat`));
    expect(screen.queryByTestId('task.fields')).toBeNull();
    // back on Details: the same form with the typed values
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    await screen.findByTestId('task.details');
    expect(within(screen.getByTestId('task.details')).getByTestId('task.fields.form.title')).toHaveValue(
      'Review all invoices',
    );
    expect(screen.getByTestId('task.start.prompt')).toHaveValue('Start with October');
    // closed forms stay closed on the way back
    fireEvent.click(screen.getByTestId('task.fields.cancel'));
    fireEvent.click(screen.getByTestId('task.start.cancel'));
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=chat`));
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}`));
    expect(screen.queryByTestId('task.fields.form')).toBeNull();
    expect(screen.queryByTestId('task.start.prompt')).toBeNull();
  });

  it('keeps a draft across a remount, never across a sign-out', async () => {
    const t = await taskWorld();
    const Draft = () => {
      const [value, set] = useDraft<string>(t.store, 'task-x edit');
      return (
        <button type="button" data-testid="draft" onClick={() => set(value === null ? 'typed' : null)}>
          {value ?? 'none'}
        </button>
      );
    };
    mount(t, [{ path: '/', element: <Draft /> }], '/');
    fireEvent.click(screen.getByTestId('draft'));
    expect(screen.getByTestId('draft')).toHaveTextContent('typed');
    cleanup();
    mount(t, [{ path: '/', element: <Draft /> }], '/');
    expect(screen.getByTestId('draft')).toHaveTextContent('typed');
    cleanup();
    // a sign-out starts a new store generation: the next user finds nothing
    t.store.reset();
    mount(t, [{ path: '/', element: <Draft /> }], '/');
    expect(screen.getByTestId('draft')).toHaveTextContent('none');
    // a closed draft is gone after a remount too
    fireEvent.click(screen.getByTestId('draft'));
    fireEvent.click(screen.getByTestId('draft'));
    cleanup();
    mount(t, [{ path: '/', element: <Draft /> }], '/');
    expect(screen.getByTestId('draft')).toHaveTextContent('none');
  });

  it('shows the fields on the tab Details only, one click from every other tab', async () => {
    const { router } = await detailsPage({ search: '?tab=chat' });
    // the other tabs show their own content only, as the design does
    expect(screen.queryByTestId('task.fields')).toBeNull();
    expect(screen.queryByTestId('task.details')).toBeNull();
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    await screen.findByTestId('task.details');
    // "Details" is the first tab: its link is the plain link of the task (ADR-105 addendum of 2026-12-02)
    expect(router.state.location.search).toBe('');
    expect(screen.getAllByTestId('task.fields')).toHaveLength(1);
    // "Claude Code" is one click away
    fireEvent.click(screen.getByTestId('task.tabs.terminal'));
    await waitFor(() => expect(screen.getByTestId('task.screen')).toHaveAttribute('data-layout', 'terminal'));
    expect(router.state.location.search).toBe('?tab=terminal');
  });

  it('names the task state of the design in the head with its ring, the merge ring for "Waiting for merge"', async () => {
    await detailsPage({ attention: record({ work_state: 'merge' }) });
    const mark = await screen.findByTestId('task.work-state');
    expect(mark).toHaveTextContent('Waiting for merge');
    expect(mark).toHaveAttribute('data-state', 'merge');
    expect(mark.querySelector('svg[data-ring="merge"]')).not.toBeNull();
  });

  it('names what the pull request lacks in place of "No agent", never "Waiting for merge"', async () => {
    const reason = 'pull_review_missing';
    await detailsPage({ attention: record({ category: 'done', reason, work_state: 'noagent' }) });
    const mark = await screen.findByTestId('task.work-state');
    expect(mark).toHaveTextContent(EN.t(`attention.reason.${reason}`));
    expect(mark).not.toHaveTextContent('Waiting for merge');
    expect(mark).toHaveAttribute('data-state', 'noagent');
  });

  it('names the state of the agent the hub derives on the record and its frames', async () => {
    const { t } = await detailsPage({ attention: record({ category: 'needs_decision', reason: 'question' }) });
    await waitFor(() => expect(field('agent')).toHaveTextContent(EN.t('attention.state.question')));
    // a newer record (a live frame) moves it; an older one is ignored
    act(() =>
      putAttention(
        t.store,
        t.org,
        record({ category: 'blocked', reason: 'session_failed', seq: 3, updated_at: '2026-11-21T12:00:03.000Z' }),
      ),
    );
    expect(field('agent')).toHaveAttribute('data-state', 'failed');
    expect(field('agent')).toHaveTextContent(EN.t('attention.state.failed'));
    act(() => putAttention(t.store, t.org, record({ seq: 2, updated_at: '2026-11-21T12:00:02.000Z' })));
    expect(field('agent')).toHaveAttribute('data-state', 'failed');
    // the hub's word stands as it is: the client reads nothing of its own into it (a closed task's record says closed)
    act(() =>
      putAttention(
        t.store,
        t.org,
        record({ category: 'done', reason: 'closed', seq: 4, updated_at: '2026-11-21T12:00:04.000Z' }),
      ),
    );
    expect(field('agent')).toHaveAttribute('data-state', 'closed');
    expect(field('agent')).toHaveTextContent(EN.t('attention.state.closed'));
    act(() =>
      putAttention(
        t.store,
        t.org,
        record({ category: 'done', reason: 'unstarted', seq: 5, updated_at: '2026-11-21T12:00:05.000Z' }),
      ),
    );
    expect(field('agent')).toHaveTextContent(EN.t('attention.state.none'));
  });

  it('says since when an open task stands still and what the hub does next, as the hub stored it (ADR-4783)', async () => {
    for (const locale of ['en', 'de'] as const) {
      const words = createI18n(locale);
      const { t } = await detailsPage({ attention: record(), locale });
      await waitFor(() => expect(field('agent')).toHaveAttribute('data-state', 'working'));
      // an older hub names no next step: nothing is said about it
      expect(screen.queryByTestId('task.details.agent.next')).toBeNull();
      let seq = 1;
      const put = (values: Partial<AttentionRow>) => {
        seq += 1;
        const updated_at = `2026-11-21T12:00:${String(seq).padStart(2, '0')}.000Z`;
        act(() => putAttention(t.store, t.org, record({ seq, updated_at, ...values })));
      };
      for (const hub_next of HUB_NEXT.filter((next) => next !== 'works')) {
        put({ category: 'done', reason: 'pull_checks_red', hub_next });
        expect(field('agent.next')).toHaveAttribute('data-next', hub_next);
        expect(field('agent.next').textContent).toBe(words.t(`attention.next.${hub_next}`));
        expect(field('agent.next').textContent).not.toContain('attention.');
        // the close of a delivered task stands behind the (i), and only where the hub may close it
        expect(screen.queryAllByTestId('task.details.agent.next.info')).toHaveLength(hub_next === 'nothing' ? 1 : 0);
        expect(field('agent.since')).toBeInTheDocument();
        expect(screen.queryByTestId('task.details.agent.reason-unknown')).toBeNull();
      }
      // a reason a later hub adds is said to be unknown, and its next step stands all the same
      put({ category: 'blocked', reason: 'a_later_reason', hub_next: 'continues' });
      expect(field('agent.reason-unknown')).toHaveTextContent(words.t('attention.reason.unknown'));
      expect(field('agent.next')).toHaveAttribute('data-next', 'continues');
      // a wait for GitHub's quota or a model reads as a wait, never "Running for"
      const since = '2026-11-21T11:00:00.000Z';
      for (const [category, reason, state] of [
        ['pending', 'github_wait', 'waits'],
        ['blocked', 'model_retry', 'paused'],
      ] as const) {
        put({ category, reason, hub_next: 'continues', since, stands_since: since });
        expect(field('agent')).toHaveAttribute('data-state', state);
        expect(field('agent.next')).toHaveAttribute('data-next', 'continues');
        expect(field('agent.since')).toBeInTheDocument();
        // the reason began with the standstill: one beginning is said once
        expect(screen.queryByTestId('task.details.agent.stands')).toBeNull();
      }
      // the whole standstill began before its present reason: both beginnings are said
      const stands_since = '2026-11-21T09:00:00.000Z';
      put({ category: 'blocked', reason: 'model_retry', hub_next: 'continues', since, stands_since });
      expect(field('agent.since')).toBeInTheDocument();
      expect(field('agent.stands').textContent).toContain(words.t('attention.stands', { duration: '' }).trim());
      // the hub still calls it working while nothing of it works: the line never says that it runs
      const nothingRuns = words.t('attention.stands', { duration: '' }).trim();
      put({ category: 'working', reason: 'subagents', hub_next: 'continues', since, stands_since });
      expect(screen.queryByTestId('task.details.agent.since')).toBeNull();
      expect(field('agent.stands').textContent).toContain(nothingRuns);
      // its device is silent: nobody knows whether something runs, so the page never says that nothing does, and says
      // since when no work is known - also where the standstill began with the reason, and where none is stored
      const long = '2026-06-01T09:00:00.000Z';
      const [before, after] = words.t('attention.stands.unknown', { duration: '|' }).split('|') as [string, string];
      const stored: (readonly [Partial<AttentionRow>, string])[] = [
        [{ category: 'working', reason: 'subagents', stands_since: long }, long],
        [{ category: 'working', reason: 'operation', stands_since: null }, since],
        [{ category: 'done', reason: 'pull_checks_red', stands_since: since }, since],
      ];
      for (const [values, began] of stored) {
        put({ hub_next: 'unknown', since, ...values });
        expect(field('agent.stands').textContent).toBe(
          `${before}${durationLabel(locale, Date.now() - Date.parse(began))}${after}`,
        );
        expect(field('agent.stands').textContent).not.toContain(nothingRuns);
        expect(field('agent.next')).toHaveAttribute('data-next', 'unknown');
        if (values.category === 'working') expect(screen.queryByTestId('task.details.agent.since')).toBeNull();
      }
      // a task an agent works on stands nowhere, and a closed one has no next step
      put({ hub_next: 'works' });
      expect(screen.queryByTestId('task.details.agent.next')).toBeNull();
      put({ category: 'done', reason: 'closed', hub_next: null });
      expect(screen.queryByTestId('task.details.agent.since')).toBeNull();
      cleanup();
    }
  });

  it('starts the panel of another task afresh: nothing of the task before is kept (a link followed)', async () => {
    const { t, router } = await detailsPage();
    const OTHER_TASK = '0190f000-0000-7000-8000-0000000000b7';
    const other = taskRow(t, { task_id: OTHER_TASK, number: 43, state: 'working' }) as TaskRow;
    t.client.on(`GET /v1/tasks/${OTHER_TASK}`, () => ({ task: other, sessions: [], transitions: [] }));
    t.client.on(`GET /v1/tasks/${OTHER_TASK}/links`, () => ({ links: [] }));
    t.client.on(`GET /v1/tasks/${OTHER_TASK}/charges`, () => ({ sessions: [], total_micro_usd: 0, next_before: null }));
    t.client.on(`GET /v1/tasks/${OTHER_TASK}/consumption`, () => consumptionBody(OTHER_TASK));
    putTasks(t.store, [other]);
    // "Add link" open on this task
    fireEvent.click(await screen.findByTestId('task.links.open'));
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: 'invoices' } });
    expect(screen.getByTestId('task.links.add')).toBeInTheDocument();
    await act(async () => router.navigate(`/o/${t.org}/t/${OTHER_TASK}?tab=details`));
    // the other task's panel: its own links read, no form of the task before
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${OTHER_TASK}/links`)).toHaveLength(1));
    expect(await screen.findByTestId('task.links.open')).toBeInTheDocument();
    expect(screen.queryByTestId('task.links.add')).toBeNull();
  });

  it('names no state while the hub has no record of the task, and ignores another task’s or a malformed one', async () => {
    const { t } = await detailsPage({ attention: null });
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1));
    expect(field('agent')).not.toHaveAttribute('data-state');
    expect(screen.queryByTestId('task.details.agent.state')).toBeNull();
    cleanup();
    const other = await detailsPage({ attention: record({ task_id: '0190f000-0000-7000-8000-000000000099' }) });
    await waitFor(() => expect(other.t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1));
    expect(other.t.store.getState().attention.rows).toEqual({});
    expect(screen.queryByTestId('task.details.agent.state')).toBeNull();
    cleanup();
    const malformed = await detailsPage({ attention: { ...record(), category: 7 } });
    await waitFor(() => expect(malformed.t.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1));
    expect(malformed.t.store.getState().attention.rows).toEqual({});
  });

  it('leaves the consumption out when the hub refuses it, shows it loading and alerts when it failed', async () => {
    let release: () => void = () => undefined;
    await detailsPage({
      consumption: () =>
        new Promise((_, reject) => {
          release = () => reject(new HubError('not_found', 404));
        }),
    });
    expect(field('consumption')).toHaveAttribute('data-state', 'loading');
    act(() => release());
    await waitFor(() => expect(screen.queryByTestId('task.details.consumption')).toBeNull());
    cleanup();
    let fail = true;
    await detailsPage({
      consumption: () => {
        if (fail) throw new HubError('unavailable', 503);
        return consumptionBody(TASK, {
          total: { ...(consumptionBody(TASK).total as object), cpu: null, memory: null, sessions: 1 },
        });
      },
    });
    await waitFor(() => expect(field('consumption')).toHaveAttribute('data-state', 'error'));
    expect(within(field('consumption')).getByRole('alert')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('task.details.consumption.reload'));
    expect(await screen.findByTestId('task.details.consumption.link')).toBeInTheDocument();
    // a single session is counted in the singular
    expect(screen.getByTestId('task.details.consumption.quiet')).toHaveTextContent(
      /^CPU not measured · memory not measured · 1 session$/,
    );
  });

  it('leaves the charges out when the hub refuses them and alerts like the tab Costs when they failed', async () => {
    let release: () => void = () => undefined;
    await detailsPage({
      charges: () =>
        new Promise((_, reject) => {
          release = () => reject(new HubError('forbidden', 403));
        }),
    });
    expect(field('charges')).toHaveAttribute('data-state', 'loading');
    expect(field('charges')).toHaveTextContent('Loading the costs…');
    act(() => release());
    await waitFor(() => expect(screen.queryByTestId('task.details.charges')).toBeNull());
    cleanup();
    await detailsPage({
      charges: () => {
        throw new HubError('not_found', 404);
      },
    });
    await waitFor(() => expect(screen.queryByTestId('task.details.charges')).toBeNull());
    cleanup();
    let fail = true;
    await detailsPage({
      charges: () => {
        if (fail) throw new HubError('unavailable', 503);
        return { sessions: [], total_micro_usd: 4_000_000, next_before: null };
      },
    });
    await waitFor(() => expect(field('charges')).toHaveAttribute('data-state', 'error'));
    const alert = within(field('charges')).getByRole('alert');
    expect(alert).toHaveAttribute('data-code', 'unavailable');
    // the text and the reasons of the tab Costs (`billing.load-failed` with `useReason`)
    const en = createI18n('en');
    expect(alert).toHaveTextContent(en.t('billing.load-failed', { reason: en.error('unavailable').title }));
    expect(screen.queryByTestId('task.details.charges.link')).toBeNull();
    // "Reload" reads again
    fail = false;
    fireEvent.click(screen.getByTestId('task.details.charges.reload'));
    expect(await screen.findByTestId('task.details.charges.link')).toHaveTextContent('$4.00');
  });

  it('never shows the charges of the task it showed before', async () => {
    // the tab of task A, then of task B; A's answer arrives last and must not replace B's total
    const t = await taskWorld();
    const B = '0190f000-0000-7000-8000-000000000002';
    putTasks(t.store, [taskRow(t) as TaskRow, taskRow(t, { task_id: B }) as TaskRow]);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    const late: ((value: unknown) => void)[] = [];
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => new Promise((resolve) => late.push(resolve)));
    t.client.on(`GET /v1/tasks/${B}/charges`, () => ({ sessions: [], total_micro_usd: 2_000_000, next_before: null }));
    const Tab = () => {
      const task = useParams().task!;
      return <DetailsTab orgId={t.org} taskId={task} />;
    };
    const { router } = mount(t, [{ path: '/t/:task', element: <Tab /> }], `/t/${TASK}`);
    expect(field('charges')).toHaveAttribute('data-state', 'loading');
    await act(() => router.navigate(`/t/${B}`));
    expect(await screen.findByTestId('task.details.charges.link')).toHaveTextContent('$2.00');
    await act(async () => late[0]!({ sessions: [], total_micro_usd: 9_000_000, next_before: null }));
    expect(screen.getByTestId('task.details.charges.link')).toHaveTextContent('$2.00');
    // the same for a refusal of A's read that arrives after B's total
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => new Promise((_, reject) => late.push(reject)));
    await act(() => router.navigate(`/t/${TASK}`));
    await act(() => router.navigate(`/t/${B}`));
    expect(await screen.findByTestId('task.details.charges.link')).toHaveTextContent('$2.00');
    await act(async () => late[1]!(new HubError('unavailable', 503)));
    expect(field('charges')).toHaveAttribute('data-state', 'ready');
  });

  it('shows the dashes and neutral labels of what is not known', async () => {
    // a hub before task numbers and before `last_change_at`, no names yet and no signed task.meta: the neutral labels
    const t = await taskWorld();
    putTasks(t.store, [taskRow(t, { last_change_at: undefined }) as TaskRow]);
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 0, next_before: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, [{ path: '/', element: <DetailsTab orgId={t.org} taskId={TASK} /> }], '/');
    // the hub computes the last change; without it the tab shows none and picks no time of its own
    expect(field('changed')).toHaveTextContent('–');
    expect(field('changed').querySelector('time')).toBeNull();
    expect(field('created-by')).toHaveTextContent('Member');
    expect(await screen.findByTestId('task.details.charges.link')).toHaveTextContent('$0.00');
  });

  it('shows an unverifiable title with its code in the head', async () => {
    const { t } = await detailsPage();
    act(() =>
      putEvents(t.store, t.wg, [
        { ...verified(t, 'task.meta', null, { seq: 2 }), status: 'unverifiable', code: 'sig_invalid' },
      ]),
    );
    act(() => putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, title_event_id: 'id-2' }]));
    expect(screen.getByTestId('task.title')).toHaveTextContent('sig_invalid');
  });

  it('waits for the task row', async () => {
    const t = await taskWorld();
    mount(t, [{ path: '/', element: <DetailsTab orgId={t.org} taskId={TASK} /> }], '/');
    expect(screen.getByTestId('task.details.loading')).toHaveTextContent('Loading the task…');
    expect(screen.queryByTestId('task.details')).toBeNull();
  });

  it('speaks German', async () => {
    await detailsPage({ locale: 'de', attention: record({ category: 'needs_decision', reason: 'approval' }) });
    expect(screen.getByTestId('task.tabs.details')).toHaveTextContent('Details');
    expect(screen.getByTestId('task.details.summary')).toHaveAccessibleName('Aktivität');
    expect(screen.getByTestId('task.fields')).toHaveAccessibleName('Zu diesem Task');
    const terms = within(screen.getByTestId('task.details.summary'))
      .getAllByRole('term')
      .map((node) => node.textContent);
    expect(terms).toEqual(['Erstellt von', 'Erstellt', 'Letzte Änderung', 'Laufzeit', 'Kosten', 'Verbrauch']);
    await waitFor(() => expect(field('agent')).toHaveTextContent('Frage an dich · Der Agent bittet um deine Freigabe'));
    cleanup();
    await detailsPage({
      locale: 'de',
      task: { state: 'closed', closed_at: '2026-11-21T12:00:00.000Z' },
      attention: record({ category: 'done', reason: 'closed' }),
    });
    await waitFor(() => expect(field('agent')).toHaveTextContent('Abgeschlossen'));
  });

  it('stacks in one column on a phone and wraps long values', async () => {
    await detailsPage();
    const list = screen.getByTestId('task.details.summary').querySelector('dl')!;
    expect(list.className).toContain('grid-cols-1');
    expect(list.className).toContain('sm:grid-cols-2');
    for (const id of ['created-by']) {
      expect(field(id)).toHaveClass('[overflow-wrap:anywhere]');
    }
    for (const id of ['task.details', 'task.details.summary']) expect(screen.getByTestId(id)).toHaveClass('min-w-0');
  });

  it('has the cards of the design: the agent with its parts, the labels with their count and "Add label"', async () => {
    const { router } = await detailsPage();
    const details = screen.getByTestId('task.details');
    // two columns from 1100 px of content, the page being the size container
    expect(details.className).toContain('[@container_(min-width:1100px)]:grid-cols-[minmax(0,2fr)_minmax(280px,1fr)]');
    expect(screen.getByTestId('task.screen').className).toContain('[container-type:inline-size]');
    // "About this task" (the fields panel) and "Activity" on the left
    expect(screen.getByTestId('task.fields')).toHaveAccessibleName('About this task');
    // the labels are not in the fields panel on this tab: they have their own card
    expect(within(screen.getByTestId('task.fields')).queryByTestId('task.labels')).toBeNull();
    // the card "Agent": the model and the handling are parts of it
    const agent = screen.getByTestId('task.details.agent-card');
    expect(within(agent).getByRole('heading', { level: 2 })).toHaveTextContent('Agent');
    expect(within(agent).getByTestId('task.model')).toBeInTheDocument();
    // the card "Labels" with its count; "Add label" opens the dialog, "Cancel" closes it without a change
    const labels = screen.getByTestId('task.labels');
    expect(within(labels).getByRole('heading', { level: 2 })).toHaveTextContent('Labels');
    expect(await within(labels).findByTestId('task.labels.count')).toHaveTextContent('0');
    fireEvent.click(within(labels).getByTestId('task.labels.edit'));
    expect(within(labels).getByTestId('task.labels.edit')).toHaveTextContent('Add label');
    expect(await screen.findByTestId('task.labels.dialog')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('task.labels.cancel'));
    await waitFor(() => expect(screen.queryByTestId('task.labels.dialog')).toBeNull());
    // the task menu of the head (writers only): "Edit fields" and "Add label" open the forms of this tab once,
    // "Link a pull request" leads to the form of the tab "Pull requests"
    fireEvent.click(screen.getByTestId('task.menu.actions.more'));
    fireEvent.click(screen.getByTestId('task.menu.edit'));
    expect(await screen.findByTestId('task.fields.form')).toBeInTheDocument();
    await waitFor(() => expect(router.state.location.search).toBe('?tab=details'));
    fireEvent.click(screen.getByTestId('task.fields.cancel'));
    fireEvent.click(screen.getByTestId('task.menu.actions.more'));
    fireEvent.click(screen.getByTestId('task.menu.label'));
    expect(await screen.findByTestId('task.labels.dialog')).toBeInTheDocument();
    await waitFor(() => expect(router.state.location.search).toBe('?tab=details'));
    fireEvent.click(screen.getByTestId('task.labels.cancel'));
    fireEvent.click(screen.getByTestId('task.menu.actions.more'));
    fireEvent.click(screen.getByTestId('task.menu.pull'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=pulls'));
  });
});

describe('the task list', () => {
  it('links every task to its tab Details', async () => {
    const t: TaskWorld = await taskWorld();
    const row = taskRow(t, { number: 42 }) as TaskRow;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row], next_before: null }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 0, next_before: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
    const { router } = mount(
      t,
      [
        { path: '/o/:org/w/:wg', element: <TaskListScreen /> },
        { path: PAGE, element: <TaskScreen /> },
      ],
      `/o/${t.org}/w/${t.wg}`,
    );
    const [entry] = await screen.findAllByTestId('tasks.row');
    // the row shows its task in the preview (here its dialog, below 1100 px); "Open task" there leads to the tab
    fireEvent.click(within(entry!).getByTestId('tasks.row.select'));
    const link = within(screen.getByTestId('tasks.preview-dialog')).getByTestId('tasks.preview.open');
    expect(link).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=details`);
    fireEvent.click(link);
    await screen.findByTestId('task.details');
    expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${TASK}`);
    expect(router.state.location.search).toBe('?tab=details');
    expect(screen.getByTestId('task.tabs.details')).toHaveAttribute('aria-current', 'page');
  });
});
