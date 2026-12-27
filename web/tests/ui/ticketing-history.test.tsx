// ADR-455 section 1 in jsdom: the task tab "History" (HistoryTab.tsx, its registration in index.tsx) – the join of the
// task's audit rows and its sealed events, the actors, every kind of value, a failed and a partial reading - with its
// ten newest entries, and the full list behind "Show all" (HistoryScreen.tsx), which shows every one of them.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { signCert } from '../../src/core/crypto/agent';
import { HubError } from '../../src/core/net/signedFetch';
import { shownKeys } from '../../src/core/store/focus';
import { type EventEntry, MAX_EVENTS, putEvents } from '../../src/core/store/slices/events';
import { historyKey, HISTORY_KINDS, HISTORY_PAGES } from '../../src/core/tasks/history';
import { setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { HistoryScreen } from '../../src/ui/screens/task/HistoryScreen';
import { tab } from '../../src/ui/task-tabs/history';
import { HistoryTab } from '../../src/ui/task-tabs/history/HistoryTab';
import { actor } from '../core/log/world';
import {
  names,
  putSealed,
  sealed as orgSealed,
  setSwitch,
  STATUS as WORK_STATUS,
  TOPIC as WORK_TOPIC,
} from '../core/work/fixtures';
import { taskRow, type TaskWorld } from '../core/tasks/world';
import {
  defs,
  entry,
  label,
  mount,
  mountPath,
  OTHER,
  STRANGER,
  TASK,
  THIRD,
  ticketWorld,
  TOPIC,
} from './ticketing-kit';

const STRANGER_ID = '0190f000-0000-7000-8000-0000000000ee';
const FOURTH = '0190f000-0000-7000-8000-000000000104';
const DEVICE_ID = '0190f000-0000-7000-8000-0000000000d1';
const SESSION_ID = '0190f000-0000-7000-8000-0000000000a1';

let seq = 0;
/** An audit row of the task (`at` seconds after noon). */
function row(t: TaskWorld, at: number, action: string, detail: Record<string, unknown>, extra = {}) {
  seq += 1;
  return {
    seq,
    at: `2026-11-21T12:00:${String(at).padStart(2, '0')}.000Z`,
    actor_id: t.me.id,
    actor_kind: 'user',
    action,
    result: 'ok',
    org_id: t.org,
    wg_id: t.wg,
    task_id: TASK,
    session_id: null,
    device_id: null,
    target_kind: 'task',
    target_id: TASK,
    detail,
    event_id: null,
    ...extra,
  };
}

/** A sealed event of the task (`at` seconds after noon). */
function sealed(
  t: TaskWorld,
  scopeSeq: number,
  at: number,
  kind: string,
  body: unknown,
  author: string = t.me.id,
): EventEntry {
  const ts = `2026-11-21T12:00:${String(at).padStart(2, '0')}.000Z`;
  return entry(t, t.wg, scopeSeq, { kind, task: TASK, ts, author }, body);
}

async function world() {
  const { t } = await ticketWorld();
  defs(t, 20, TOPIC, [{ id: '2925be74-42cf-7111-8e3a-b94aa95c3d3d', name: 'Points', type: 'integer' }]);
  label(t, 21, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug' });
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow, taskRow(t, { task_id: OTHER, number: 12 }) as TaskRow]);
  return t;
}

/** The changes and who made them, in the order they happened (the list shows the newest first). */
const what = () =>
  screen
    .getAllByTestId('task.history.what')
    .map((node) => node.textContent)
    .reverse();
const who = () =>
  screen
    .getAllByTestId('task.history.who')
    .map((node) => node.textContent)
    .reverse();
const showAll = (t: TaskWorld) =>
  mountPath(t, '/o/:org/t/:task/history', <HistoryScreen />, `/o/${t.org}/t/${TASK}/history`);

describe('the history tab', () => {
  it('is registered as a task tab', () => {
    expect(tab).toMatchObject({ id: 'history', order: 45, labelKey: 'ticketing.history.tab', Component: HistoryTab });
  });

  it('joins the audit rows and the sealed events with every kind of value and actor', async () => {
    const t = await world();
    const rows = [
      row(t, 1, 'task.create', { captured: true }),
      row(t, 2, 'task.fields', { status: 'completed' }, { actor_id: SESSION_ID, actor_kind: 'main_agent' }),
      row(t, 3, 'task.fields', { status: 'todo' }, { actor_id: DEVICE_ID, actor_kind: 'device' }),
      row(t, 4, 'task.close', {}, { actor_id: null, actor_kind: 'platform' }),
      row(t, 5, 'task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'in' }, { agent_id: SESSION_ID }),
      row(t, 6, 'task.unlink', { kind: 'relates', other_task_id: THIRD, direction: 'out' }),
      row(t, 7, 'task.unlink', { kind: 'duplicates', other_task_id: FOURTH, direction: 'in' }),
      row(t, 8, 'task.fields', { assignee_id: t.me.id, topic_id: TOPIC, urgency: 'low' }),
      row(t, 9, 'task.fields', { topic_id: null }, { actor_id: STRANGER_ID }),
    ].reverse();
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null, actors: {} }));
    // a linked task the hub refuses is unreadable; one it cannot answer for now stays unnamed
    t.client.on(`GET /v1/tasks/${THIRD}`, () => {
      throw new HubError('not_found', 404);
    });
    t.client.on(`GET /v1/tasks/${FOURTH}`, () => {
      throw new HubError('unavailable', 503);
    });
    putEvents(t.store, t.wg, [
      sealed(t, 10, 10, 'task.meta', { title: 'Alpha' }),
      sealed(
        t,
        11,
        11,
        'task.fields',
        {
          values: { '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 3, '52c6acd2-f87d-77a4-8a00-c92486edfbda': 'x' },
          labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '30767a91-2285-7aaa-89f8-9b991911fbcc'],
        },
        STRANGER_ID,
      ),
      sealed(t, 12, 12, 'task.fields', { values: {}, labels: [] }),
      { ...sealed(t, 13, 13, 'task.meta', null), status: 'locked' },
    ]);
    // the full list: every entry, and no line beside them
    showAll(t);
    expect(screen.getByTestId('task.history.loading')).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry')).toHaveLength(22));
    expect(screen.queryByTestId('task.history.page.intro')).toBeNull();
    // only the task's own audit actions are read
    expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)[0]!.target).toContain('action=task');
    expect(screen.queryByTestId('task.history.partial')).toBeNull();
    expect(screen.queryByTestId('task.history.empty')).toBeNull();
    expect(what()).toEqual([
      'Captured the task',
      'Ticket status: – → To do',
      'Ticket status: To do → Completed',
      'Ticket status: Completed → To do',
      'Reopened the task',
      'Closed the task',
      'Ticket status: To do → Completed',
      'Added the link: is blocked by #12',
      'Removed the link: relates to a task you cannot read',
      'Removed the link: is duplicated by Another task',
      'Urgency: not recorded → Low',
      'Person: not recorded → Ada',
      'Topic: not recorded → Billing',
      'Topic: Billing → –',
      'Title: – → Alpha',
      'Points: – → 3',
      'Unknown field: – → x',
      'Labels: – → Bug, Label',
      'Points: 3 → –',
      'Unknown field: x → –',
      'Labels: Bug, Label → –',
      'Changed sealed fields (locked: no key to read them, or a version this browser does not know)',
    ]);
    expect(who()[0]).toBe('Ada');
    expect(who()[1]).toBe('Ada');
    expect(who()[2]).toBe('An agent');
    expect(who()[3]).toBe('An execution device');
    expect(who()[5]).toBe('The platform');
    // an author the directory does not name
    expect(who()[13]).toBe('Name not known yet');
    expect(screen.getAllByTestId('task.history.by-agent')).toHaveLength(2);
    expect(screen.getAllByTestId('task.history.entry').at(-1)).toHaveAttribute('data-source', 'audit');
    // the kit's relative time, the exact time on demand; the change in bold as the design's title column
    expect(screen.getAllByTestId('task.history.time').at(-1)!.querySelector('time')).toHaveAttribute(
      'dateTime',
      '2026-11-21T12:00:01.000Z',
    );
    expect(screen.getAllByTestId('task.history.what')[0]).toHaveClass('font-semibold');
    // an event of another task changes nothing shown: the same entries, rendered as they were
    const before = what();
    act(() => putEvents(t.store, t.wg, [entry(t, t.wg, 40, { kind: 'task.meta', task: OTHER }, { title: 'Other' })]));
    expect(what()).toEqual(before);
  });

  it('reads the audit rows again on a live change of the task, keeping the shown history meanwhile', async () => {
    const t = await world();
    let rows = [row(t, 1, 'task.create', { captured: true })];
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [...rows].reverse(), next_before: null, actors: {} }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    expect(screen.getByTestId('task.history.body')).toHaveAttribute('aria-busy', 'true');
    await waitFor(() => expect(what()).toEqual(['Captured the task', 'Ticket status: – → To do']));
    expect(screen.getByTestId('task.history.body')).toHaveAttribute('aria-busy', 'false');
    expect(screen.queryByTestId('task.history.overview.show-all')).toBeNull();
    const reads = t.client.of(`GET /v1/orgs/${t.org}/audit`).length;
    // the task is closed elsewhere: its row arrives live, the audit is read again
    rows = [...rows, row(t, 2, 'task.close', {})];
    act(() =>
      putTasks(t.store, [
        taskRow(t, { number: 7, state: 'closed', last_activity_at: '2026-11-21T12:00:02.000Z' }) as TaskRow,
      ]),
    );
    expect(screen.queryByTestId('task.history.loading')).toBeNull();
    await waitFor(() =>
      expect(what()).toEqual([
        'Captured the task',
        'Ticket status: – → To do',
        'Closed the task',
        'Ticket status: To do → Completed',
      ]),
    );
    expect(t.client.of(`GET /v1/orgs/${t.org}/audit`).length).toBe(reads + 1);
  });

  it('runs one reading at a time: live changes meanwhile ask for one more, read when it answers', async () => {
    const t = await world();
    const answers: ((value: unknown) => void)[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => new Promise((resolve) => answers.push(resolve)));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(answers).toHaveLength(1));
    // three live changes of the task while the first reading still runs: no second reading starts yet
    for (const second of ['02', '03', '04']) {
      act(() =>
        putTasks(t.store, [
          taskRow(t, { number: 7, state: 'closed', last_activity_at: `2026-11-21T12:00:${second}.000Z` }) as TaskRow,
        ]),
      );
    }
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(answers).toHaveLength(1);
    // the first reading answers and is shown; then exactly one more reading starts for all three changes
    await act(async () =>
      answers[0]!({ rows: [row(t, 1, 'task.create', { captured: true })], next_before: null, actors: {} }),
    );
    await waitFor(() => expect(what()).toContain('Captured the task'));
    await waitFor(() => expect(answers).toHaveLength(2));
    const closed = [row(t, 2, 'task.close', {}), row(t, 1, 'task.create', { captured: true })];
    await act(async () => answers[1]!({ rows: closed, next_before: null, actors: {} }));
    await waitFor(() => expect(what()).toContain('Closed the task'));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(answers).toHaveLength(2);
  });

  it('names the person whose instruction an agent followed, else "An agent"', async () => {
    const t = await world();
    const rows = [
      row(t, 2, 'task.fields', { urgency: 'low' }, { actor_id: SESSION_ID, actor_kind: 'subagent' }),
      row(
        t,
        1,
        'task.fields',
        { urgency: 'high' },
        {
          actor_id: SESSION_ID,
          actor_kind: 'main_agent',
          on_behalf_of: t.me.id,
        },
      ),
    ];
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null, actors: {} }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    expect(who()).toEqual(['Ada', 'An agent']);
    expect(screen.getAllByTestId('task.history.by-agent')).toHaveLength(2);
  });

  it('names the person behind an agent account, marked "by agent"', async () => {
    const t = await world();
    const bot = await actor('bot');
    const pub = bot.identity.public();
    const cert = await signCert(t.me.identity.sig.privateKey, { agent: bot.id, pub, user: t.me.id, gen: 1 });
    t.world.add(bot);
    await t.world.batch(t.me, [
      { type: 'agent_add', subject: bot.id, user: t.me.id, pub, gen: 1, cert, alongside: true },
    ]);
    setLog(t.store, t.org, t.world.log!);
    const rows = [row(t, 1, 'task.fields', { urgency: 'high' }, { actor_id: bot.id, actor_kind: 'agent' })];
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null, actors: {} }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    expect(who()).toEqual(['Ada']);
    expect(screen.getByTestId('task.history.by-agent')).toBeInTheDocument();
  });

  it('reports a failed reading, retries, and says how far a partial reading went', async () => {
    const t = await world();
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { rows: [row(t, 1, 'task.create', { urgency: 'high' })], next_before: null, actors: {} };
    });
    // the events have older pages than are read (each page leads further back)
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => ({
      events: [],
      next_before: Math.min(Number(/before=(\d+)/.exec(target)![1]) - 1, 1000),
    }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />, 'de');
    expect(await screen.findByTestId('task.history.error')).toHaveTextContent(
      'Der Verlauf konnte nicht gelesen werden',
    );
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Erneut versuchen' }));
    expect(screen.getByTestId('task.history.loading')).toBeInTheDocument();
    // the cut source is named: the task's sealed field events (the audit rows were read to their start)
    const partial = await screen.findByTestId('task.history.partial');
    expect(screen.getAllByTestId('task.history.partial')).toHaveLength(1);
    expect(partial).toHaveAttribute('data-source', 'event');
    expect(partial.textContent).toBe(
      'Gelesen wurden nur die neuesten 0 versiegelten Feld-Ereignisse dieser Aufgabe; ältere werden nicht gezeigt.',
    );
    expect(what()).toEqual(['Hat die Aufgabe angelegt', 'Ticket-Status: – → In Arbeit', 'Dringlichkeit: – → Hoch']);
  });

  it('marks only the kind read partially: the title read to its start shows its first event as a change', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null, actors: {} }));
    // task.meta is read to its start; task.fields has older pages than are read
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) =>
      target.includes('kinds=task.meta')
        ? { events: [], next_before: null }
        : { events: [], next_before: Math.min(Number(/before=(\d+)/.exec(target)![1]) - 1, 1000) },
    );
    putEvents(t.store, t.wg, [
      sealed(t, 10, 10, 'task.meta', { title: 'Alpha' }),
      sealed(t, 11, 11, 'task.fields', { values: { '2925be74-42cf-7111-8e3a-b94aa95c3d3d': 3 }, labels: [] }),
    ]);
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    expect(what()).toEqual([
      'Title: – → Alpha',
      'The oldest state read (older changes of the sealed fields were not read)',
    ]);
  });

  it('says how many events failed verification, and the next change of that kind starts from locked', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null, actors: {} }));
    const stored = (scope_seq: number) => ({
      scope_seq,
      received_at: null,
      event: { header: { id: `e${scope_seq}` } },
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) =>
      target.includes('kinds=task.meta')
        ? { events: [stored(12), stored(11), stored(10)], next_before: null }
        : { events: [], next_before: null },
    );
    putEvents(t.store, t.wg, [
      sealed(t, 10, 10, 'task.meta', { title: 'Alpha' }),
      { ...sealed(t, 11, 11, 'task.meta', null), status: 'unverifiable', header: null, code: 'signature_invalid' },
      sealed(t, 12, 12, 'task.meta', { title: 'Alpha' }),
    ]);
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    expect(await screen.findByTestId('task.history.unverified')).toHaveTextContent(
      '1 sealed field events of this task failed verification and are not shown',
    );
    expect(what()).toEqual(['Title: – → Alpha', 'Title: locked → Alpha']);
  });

  it('says that the audit cannot be read when the hub refuses it (403), and offers to try again', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    const failed = await screen.findByTestId('task.history.error');
    expect(failed).toHaveTextContent('The history could not be read: No access');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    expect(screen.queryByTestId('task.history.list')).toBeNull();
    expect(screen.queryByTestId('task.history.empty')).toBeNull();
  });

  it('shows the ten newest entries with one link to the full list, which searches who and what', async () => {
    const t = await world();
    const rows = Array.from({ length: 130 }, (_, index) =>
      row(
        t,
        0,
        'task.fields',
        { urgency: index % 2 === 0 ? 'high' : 'low' },
        { at: new Date(Date.UTC(2026, 10, 21, 12, 0, 130 - index)).toISOString() },
      ),
    );
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null, actors: {} }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry')).toHaveLength(10));
    // the newest change first; the hub names no size of the history, so the link names none
    expect(screen.getAllByTestId('task.history.what')[0]).toHaveTextContent('Urgency: Low → High');
    expect(screen.getAllByTestId('task.history.time')[0]!.querySelector('time')).toHaveAttribute(
      'dateTime',
      rows[0]!.at,
    );
    const all = screen.getByTestId('task.history.overview.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/history`);
    cleanup();
    showAll(t);
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry').length).toBeGreaterThan(10));
    expect(screen.getByTestId('task.history.page.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=history`);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search the history' }), {
      target: { value: 'not recorded' },
    });
    await waitFor(() => expect(what()).toEqual(['Urgency: not recorded → Low']));
  });

  it('reads at most HISTORY_PAGES audit pages and says how far it read back', async () => {
    const t = await world();
    const perPage = 2;
    // the hub holds more pages than are read: 25 pages of two task.fields rows, newest first, always with an older page
    const rows = Array.from({ length: 25 * perPage }, (_, index) =>
      row(t, 59 - index, 'task.fields', { urgency: index % 2 === 0 ? 'high' : 'low' }),
    );
    t.client.on(`GET /v1/orgs/${t.org}/audit`, (_body, target) => {
      const page = Number(/before=c(\d+)/.exec(target)?.[1] ?? 0);
      return { rows: rows.slice(page * perPage, (page + 1) * perPage), next_before: `c${page + 1}`, actors: {} };
    });
    // the events are complete: the notice comes from the audit bound alone
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    showAll(t);
    const read = HISTORY_PAGES * perPage;
    const partial = await screen.findByTestId('task.history.partial');
    expect(screen.getAllByTestId('task.history.partial')).toHaveLength(1);
    expect(partial).toHaveAttribute('data-source', 'audit');
    expect(partial.textContent).toBe(
      `Only the newest ${read} audit rows of this task were read; older ones are not shown.`,
    );
    // each page follows the previous page's cursor, and the cursor of the last page read is never followed
    const cursors = t.client
      .of(`GET /v1/orgs/${t.org}/audit`)
      .map((call) => new URLSearchParams(call.target.split('?')[1]).get('before'));
    expect(cursors).toEqual([null, ...Array.from({ length: HISTORY_PAGES - 1 }, (_, index) => `c${index + 1}`)]);
    await act(async () => undefined);
    expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(HISTORY_PAGES);
    // the entries are the rows read: the oldest one starts from "not recorded"
    expect(screen.getByTestId('task.history.page.count')).toHaveTextContent(String(read));
    expect(what().at(-1)).toBe('Urgency: Low → High');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'not recorded' } });
    await waitFor(() => expect(what()).toEqual(['Urgency: not recorded → Low']));
  });

  it('keeps the shown history when the store is full of other titles, and lets it go when the tab is closed', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 10 }));
    // the event as received carries its signed header (what the store's lists match a task by)
    const title = sealed(t, 10, 10, 'task.meta', { title: 'Alpha' });
    putEvents(t.store, t.wg, [{ ...title, event: { header: { kind: 'task.meta', task: TASK } } }]);
    const shown = mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(what()).toEqual(['Title: – → Alpha']));
    const keys = HISTORY_KINDS.map((kind) => historyKey(t.wg, TASK, kind));
    expect([...shownKeys(t.store)]).toEqual(expect.arrayContaining(keys));
    // the reading recorded how far it read each kind (to the start)
    await waitFor(() => expect(keys.map((key) => t.store.getState().pages[key]?.before)).toEqual([null, null]));
    // titles of other tasks beyond the store's bound (as title pages pulled for other views): the oldest events go,
    // but not those of the shown history
    act(() =>
      putEvents(
        t.store,
        t.wg,
        Array.from({ length: MAX_EVENTS + 10 }, (_, index) =>
          entry(t, t.wg, 100 + index, { kind: 'task.meta', task: `other-${index}` }, { title: `Other ${index}` }),
        ),
      ),
    );
    expect(t.store.getState().events[t.wg]!.entries.has(10)).toBe(true);
    expect(what()).toEqual(['Title: – → Alpha']);
    shown.view.unmount();
    for (const key of keys) {
      expect(shownKeys(t.store).has(key)).toBe(false);
      expect(t.store.getState().pages[key]).toBeUndefined();
    }
  });

  it('drops a reading that answers after the task moved to another workgroup', async () => {
    const t = await world();
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => new Promise((resolve) => (answer = resolve)));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(1));
    const first = answer;
    // the task moves while the first reading runs: a new reading starts, the first one's answer changes nothing
    act(() => putTasks(t.store, [taskRow(t, { number: 7, wg_id: 'moved' }) as TaskRow]));
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(2));
    await act(async () => first({ rows: [row(t, 1, 'task.close', {})], next_before: null }));
    expect(screen.getByTestId('task.history.loading')).toBeInTheDocument();
    t.client.on('GET /v1/scopes/moved/events', () => ({ events: [], next_before: null, head: 0 }));
    await act(async () => answer({ rows: [], next_before: null }));
    // the second reading's answer: nothing recorded, not the first reading's close
    expect(await screen.findByTestId('task.history.empty')).toBeInTheDocument();
  });

  it('says when nothing was recorded, reads without the organization log and waits for the task row', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }));
    const first = mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    expect(await screen.findByTestId('task.history.empty')).toBeInTheDocument();
    first.view.unmount();

    // an answer that arrives after the tab is gone is dropped
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => new Promise((resolve) => (answer = resolve)));
    const gone = mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(2));
    gone.view.unmount();
    await act(async () => answer({ rows: [], next_before: null }));
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }));

    // an organization the store holds no log of: authors are read as persons
    t.client.on(`GET /v1/orgs/${STRANGER}/audit`, () => ({ rows: [], next_before: null }));
    putEvents(t.store, t.wg, [sealed(t, 10, 10, 'task.meta', { title: 'Alpha' })]);
    const second = mount(t, <HistoryTab orgId={STRANGER} taskId={TASK} />);
    await waitFor(() => expect(what()).toEqual(['Title: – → Alpha']));
    expect(screen.queryByTestId('task.history.by-agent')).toBeNull();
    second.view.unmount();

    // a task the store does not hold yet: no reading until its row arrives
    mount(t, <HistoryTab orgId={t.org} taskId={THIRD} />);
    await act(async () => undefined);
    expect(screen.getByTestId('task.history.loading')).toBeInTheDocument();
    expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(2);
    act(() => putTasks(t.store, [taskRow(t, { task_id: THIRD }) as TaskRow]));
    expect(await screen.findByTestId('task.history.empty')).toBeInTheDocument();
  });
});

// WM-06 (ADR-906 section 2, "Keys everywhere"): with work management on, a linked task whose topic has keys is named by
// its key, one without a key by its handle as before; with the switch off, and on a hub from before it, the entry reads
// exactly as before.
describe('the history tab names a linked task by its key', () => {
  async function linked(on: boolean | null) {
    const t = await world();
    setSwitch(t.store, on);
    putSealed(t.store, t.org, names(t.org));
    putTasks(t.store, [
      taskRow(t, { task_id: OTHER, number: 12, key: { topic_id: WORK_TOPIC, number: 4 } }) as TaskRow,
      taskRow(t, { task_id: THIRD, number: 13 }) as TaskRow,
    ]);
    const rows = [
      row(t, 2, 'task.unlink', { kind: 'relates', other_task_id: THIRD, direction: 'out' }),
      row(t, 1, 'task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'in' }),
    ];
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null, actors: {} }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    return what().filter((text) => text?.includes('link'));
  }

  it('by its key while the switch is on, by its handle where its topic has no keys', async () => {
    expect(await linked(true)).toEqual(['Added the link: is blocked by SEC-4', 'Removed the link: relates to #13']);
  });

  it('by its number as before while the switch is off', async () => {
    const before = ['Added the link: is blocked by #12', 'Removed the link: relates to #13'];
    expect(await linked(false)).toEqual(before);
  });

  it('by its number as before on a hub without the switch', async () => {
    expect(await linked(null)).toEqual(['Added the link: is blocked by #12', 'Removed the link: relates to #13']);
  });
});

// WM-06 (ADR-906 sections 3 and 12): a move into an own status reads as that status's name - through the shared naming
// (`statusLabel`), so a reader who cannot open the organization's names, and a status without a name, read the
// category as before; a move between two own statuses of one category (the hub records the status ID alone) is a change.
describe('the history tab names an own status by its name', () => {
  const NAMELESS = '0190f000-0000-7000-8000-00000000f1ff';

  async function moved(on: boolean | null, opened: boolean) {
    cleanup();
    const t = await world();
    setSwitch(t.store, on);
    if (opened) putSealed(t.store, t.org, names(t.org));
    const rows = [
      row(t, 1, 'task.create', { captured: true }),
      row(t, 2, 'task.fields', { status: 'inProgress', status_id: WORK_STATUS }),
      row(t, 3, 'task.fields', { status_id: NAMELESS }),
      row(t, 4, 'task.fields', { status: 'completed', status_id: null }),
    ].reverse(); // the hub answers the newest first
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null, actors: {} }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    return what().filter((text) => text?.startsWith('Ticket status'));
  }

  it('by its name while the switch is on and the reader opened the names', async () => {
    expect(await moved(true, true)).toEqual([
      'Ticket status: – → To do',
      'Ticket status: To do → In review',
      'Ticket status: In review → Begun',
      'Ticket status: Begun → Completed',
    ]);
  });

  it('by its category for a reader without the names, while the switch is off and on an older hub', async () => {
    const categories = [
      'Ticket status: – → To do',
      'Ticket status: To do → Begun',
      'Ticket status: Begun → Begun',
      'Ticket status: Begun → Completed',
    ];
    expect(await moved(true, false)).toEqual(categories);
    expect(await moved(false, true)).toEqual(categories);
    expect(await moved(null, true)).toEqual(categories);
  });
});

// WM-15b (ADR-906 sections 8 and 10): a change a rule made - the hub's own row that names the rule and its run - reads as
// made by that rule, by its sealed name; "A rule" where the name cannot be read; "The platform" as before while the
// switch is off and on an older hub, and the names are read only while it is on.
describe('the history tab names the rule of a change a rule made', () => {
  const RULE = '0190f000-0000-7000-8000-0000000e0001';
  const RUN = '0190f000-0000-7000-8000-0000000b0001';

  async function ruled(on: boolean | null, named: boolean) {
    cleanup();
    const t = await world();
    setSwitch(t.store, on);
    if (named)
      putSealed(t.store, t.org, [orgSealed(t.org, 50, 'rule.profile', RULE, { name: 'Close finished epics' })]);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    const rows = [
      row(t, 1, 'task.create', { captured: true }),
      row(
        t,
        2,
        'task.fields',
        { status: 'completed', rule_id: RULE, run_id: RUN },
        { actor_id: null, actor_kind: 'hub' },
      ),
      row(t, 3, 'task.close', {}, { actor_id: null, actor_kind: 'platform' }),
    ].reverse(); // the hub answers the newest first
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null, actors: {} }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    return { t, who: who() };
  }

  it('by its sealed name while the switch is on, and reads the names once', async () => {
    const { t, who: shown } = await ruled(true, true);
    expect(shown).toContain('Rule “Close finished epics”');
    // the close without a rule stays the platform's
    expect(shown).toContain('The platform');
    await waitFor(() =>
      expect(
        t.client.of(`GET /v1/scopes/${t.org}/events`).some((call) => call.target.includes('kinds=rule.profile')),
      ).toBe(true),
    );
  });

  it('as "A rule" without its name, and as the platform while the switch is off and on an older hub', async () => {
    expect((await ruled(true, false)).who).toContain('A rule');
    for (const on of [false, null]) {
      const { t, who: shown } = await ruled(on, true);
      expect(shown).not.toContain('Rule “Close finished epics”');
      expect(shown.filter((text) => text === 'The platform')).toHaveLength(2);
      expect(
        t.client.of(`GET /v1/scopes/${t.org}/events`).filter((call) => call.target.includes('kinds=rule.profile')),
      ).toEqual([]);
    }
  });
});
