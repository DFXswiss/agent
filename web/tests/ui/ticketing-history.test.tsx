// ADR-455 section 1 in jsdom: the task tab "History" (HistoryTab.tsx, its registration in index.tsx) – the hub's
// page of the task's audit rows and sealed events, the actors, every kind of value, a failed read - with its ten newest
// entries, and the full list behind "Show all" (HistoryScreen.tsx), which reads every one of them.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { signCert } from '../../src/core/crypto/agent';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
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
import { readOn, toEnd } from './reach';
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

const PATH = `GET /v1/tasks/${TASK}/history`;
type Row = ReturnType<typeof row>;
/** An entry of the hub's answer: an audit row with the values before it. */
const ofRow = (audit: Row, old: Record<string, unknown> = {}) => ({
  id: `a${audit.seq}`,
  at: audit.at,
  source: 'audit',
  row: audit,
  old,
});
const stored = (scope_seq: number) => ({ scope_seq, received_at: null, event: { header: { id: `e${scope_seq}` } } });
/** An entry of the hub's answer: a sealed event with the one of its kind before it. */
const ofEvent = (scopeSeq: number, previous: number | null = null) => ({
  id: `e${scopeSeq}`,
  at: `2026-11-21T12:00:${String(scopeSeq).padStart(2, '0')}.000Z`,
  source: 'event',
  event: stored(scopeSeq),
  previous: previous === null ? null : stored(previous),
});
/** The hub's answers over `entries`, the newest first: pages by `before` and `limit`, with the number of all. */
const answer =
  (entries: readonly unknown[], total: number = entries.length) =>
  (_body: unknown, target: string) => {
    const query = new URLSearchParams(target.split('?')[1]);
    const from = Number(query.get('before') ?? 0);
    const next = from + Number(query.get('limit'));
    return { entries: entries.slice(from, next), next_before: next < entries.length ? String(next) : null, total };
  };

async function world() {
  const { t } = await ticketWorld();
  defs(t, 20, TOPIC, [{ id: '2925be74-42cf-7111-8e3a-b94aa95c3d3d', name: 'Points', type: 'integer' }]);
  label(t, 21, '2804bad6-fe94-7a55-8f18-b2b37e300919', { name: 'Bug' });
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow, taskRow(t, { task_id: OTHER, number: 12 }) as TaskRow]);
  return t;
}

/** The changes of each entry, a line each, and who made them, in the order they happened (the list shows the newest
 *  first). */
const changes = () =>
  screen
    .getAllByTestId('task.history.what')
    .map((node) => node.textContent!.split('\n'))
    .reverse();
const what = () => changes().flat();
const who = () =>
  screen
    .getAllByTestId('task.history.who')
    .map((node) => node.textContent)
    .reverse();
const showAll = (t: TaskWorld) =>
  mountPath(t, '/o/:org/t/:task/history', <HistoryScreen />, `/o/${t.org}/t/${TASK}/history`);

/** `count` changes of the urgency, the newest first. */
const urgencies = (t: TaskWorld, count: number) =>
  Array.from({ length: count }, (_, index) => {
    const at = new Date(Date.UTC(2026, 10, 21, 12, 0, count - index)).toISOString();
    const [next, old] = index % 2 === 0 ? ['high', 'low'] : ['low', 'high'];
    return ofRow(row(t, 0, 'task.fields', { urgency: next }, { at }), index === count - 1 ? {} : { urgency: old });
  });

describe('the history tab', () => {
  it('is registered as a task tab', () => {
    expect(tab).toMatchObject({ id: 'history', order: 45, labelKey: 'ticketing.history.tab', Component: HistoryTab });
  });

  it('shows rows and events with every kind of value and actor, an entry with all it changed', async () => {
    const t = await world();
    const entries = [
      ofRow(row(t, 1, 'task.create', { captured: true })),
      ofRow(row(t, 2, 'task.fields', { status: 'completed' }, { actor_id: SESSION_ID, actor_kind: 'main_agent' }), {
        status: 'todo',
      }),
      ofRow(row(t, 3, 'task.fields', { status: 'todo' }, { actor_id: DEVICE_ID, actor_kind: 'device' }), {
        status: 'completed',
      }),
      ofRow(row(t, 4, 'task.close', {}, { actor_id: null, actor_kind: 'platform' }), { status: 'todo' }),
      ofRow(
        row(t, 5, 'task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'in' }, { agent_id: SESSION_ID }),
      ),
      ofRow(row(t, 6, 'task.unlink', { kind: 'relates', other_task_id: THIRD, direction: 'out' })),
      ofRow(row(t, 7, 'task.unlink', { kind: 'duplicates', other_task_id: FOURTH, direction: 'in' })),
      ofRow(row(t, 8, 'task.fields', { assignee_id: t.me.id, topic_id: TOPIC, urgency: 'low' })),
      ofRow(row(t, 9, 'task.fields', { topic_id: null }, { actor_id: STRANGER_ID }), { topic_id: TOPIC }),
      ofEvent(10),
      ofEvent(11),
      ofEvent(12, 11),
      ofEvent(13, 10),
      ofEvent(14, 13),
      ofEvent(15, 14),
    ].reverse();
    t.client.on(PATH, answer(entries));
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
      { ...sealed(t, 14, 14, 'task.meta', null), status: 'unverifiable', header: null, code: 'signature_invalid' },
      sealed(t, 15, 15, 'task.meta', { title: 'Alpha' }),
    ]);
    // the full list: every entry, and no line beside them
    showAll(t);
    expect(screen.getByTestId('task.history.loading')).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry')).toHaveLength(15));
    expect(screen.queryByTestId('task.history.page.intro')).toBeNull();
    expect(t.client.of(PATH).map((call) => call.target)).toEqual([`/v1/tasks/${TASK}/history?limit=100`]);
    expect(screen.queryByTestId('task.history.empty')).toBeNull();
    expect(changes()).toEqual([
      ['Captured the task', 'Ticket status: – → To do'],
      ['Ticket status: To do → Completed'],
      ['Ticket status: Completed → To do', 'Reopened the task'],
      ['Closed the task', 'Ticket status: To do → Completed'],
      ['Added the link: is blocked by #12'],
      ['Removed the link: relates to a task you cannot read'],
      ['Removed the link: is duplicated by Another task'],
      ['Urgency: not recorded → Low', 'Person: not recorded → Ada', 'Topic: not recorded → Billing'],
      ['Topic: Billing → –'],
      ['Title: – → Alpha'],
      ['Points: – → 3', 'Unknown field: – → x', 'Labels: – → Bug, Label'],
      ['Points: 3 → –', 'Unknown field: x → –', 'Labels: Bug, Label → –'],
      ['Changed sealed fields (locked: no key to read them, or a version this browser does not know)'],
      ['Changed sealed fields (not shown: the change failed verification)'],
      ['Title: locked → Alpha'],
    ]);
    expect(who()).toEqual([
      'Ada',
      'An agent',
      'An execution device',
      'The platform',
      'Ada',
      'Ada',
      'Ada',
      'Ada',
      // an author the directory does not name
      'Name not known yet',
      'Ada',
      'Name not known yet',
      'Ada',
      'Ada',
      '–',
      'Ada',
    ]);
    expect(screen.getAllByTestId('task.history.by-agent')).toHaveLength(2);
    expect(screen.getAllByTestId('task.history.entry').at(-1)).toHaveAttribute('data-source', 'audit');
    expect(screen.getAllByTestId('task.history.entry').at(-1)).toHaveAttribute('data-field', 'captured status');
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

  it('reads the page again on a live change of the task, keeping the shown history meanwhile', async () => {
    const t = await world();
    const captured = ofRow(row(t, 1, 'task.create', { captured: true }));
    t.client.on(PATH, answer([captured]));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    expect(screen.getByTestId('task.history.body')).toHaveAttribute('aria-busy', 'true');
    await waitFor(() => expect(what()).toEqual(['Captured the task', 'Ticket status: – → To do']));
    expect(screen.getByTestId('task.history.body')).toHaveAttribute('aria-busy', 'false');
    expect(screen.queryByTestId('task.history.overview.show-all')).toBeNull();
    expect(t.client.of(PATH).map((call) => call.target)).toEqual([`/v1/tasks/${TASK}/history?limit=10`]);
    // the task is closed elsewhere: its row arrives live, the page is read again
    t.client.on(PATH, answer([ofRow(row(t, 2, 'task.close', {}), { status: 'todo' }), captured]));
    act(() =>
      putTasks(t.store, [
        taskRow(t, { number: 7, state: 'closed', last_activity_at: '2026-11-21T12:00:02.000Z' }) as TaskRow,
      ]),
    );
    expect(screen.queryByTestId('task.history.loading')).toBeNull();
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry')).toHaveLength(2));
    expect(t.client.of(PATH)).toHaveLength(2);
  });

  it('runs one reading at a time: live changes meanwhile ask for one more, read when it answers', async () => {
    const t = await world();
    const answers: ((value: unknown) => void)[] = [];
    t.client.on(PATH, () => new Promise((resolve) => answers.push(resolve)));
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
    const captured = ofRow(row(t, 1, 'task.create', { captured: true }));
    await act(async () => answers[0]!({ entries: [captured], next_before: null, total: 1 }));
    await waitFor(() => expect(what()).toContain('Captured the task'));
    await waitFor(() => expect(answers).toHaveLength(2));
    const closed = ofRow(row(t, 2, 'task.close', {}), { status: 'todo' });
    await act(async () => answers[1]!({ entries: [closed, captured], next_before: null, total: 2 }));
    await waitFor(() => expect(what()).toContain('Closed the task'));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(answers).toHaveLength(2);
  });

  it('names the person whose instruction an agent followed, else "An agent"', async () => {
    const t = await world();
    const agent = { actor_id: SESSION_ID, actor_kind: 'main_agent' };
    const entries = [
      ofRow(row(t, 2, 'task.fields', { urgency: 'low' }, { ...agent, actor_kind: 'subagent' })),
      ofRow(row(t, 1, 'task.fields', { urgency: 'high' }, { ...agent, on_behalf_of: t.me.id })),
    ];
    t.client.on(PATH, answer(entries));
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
    const entries = [ofRow(row(t, 1, 'task.fields', { urgency: 'high' }, { actor_id: bot.id, actor_kind: 'agent' }))];
    t.client.on(PATH, answer(entries));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    expect(who()).toEqual(['Ada']);
    expect(screen.getByTestId('task.history.by-agent')).toBeInTheDocument();
  });

  it('says why a read failed and reads again on request; a failed later read keeps what is shown', async () => {
    const t = await world();
    const refuse = () => {
      throw new HubError('forbidden', 403);
    };
    t.client.on(PATH, refuse);
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />, 'de');
    expect(await screen.findByTestId('task.history.error')).toHaveTextContent(
      'Der Verlauf konnte nicht gelesen werden',
    );
    expect(screen.queryByTestId('task.history.list')).toBeNull();
    expect(screen.queryByTestId('task.history.empty')).toBeNull();
    t.client.on(PATH, answer([ofRow(row(t, 1, 'task.create', { urgency: 'high' }))]));
    fireEvent.click(screen.getByRole('button', { name: 'Erneut versuchen' }));
    const lines = ['Hat die Aufgabe angelegt', 'Ticket-Status: – → In Arbeit', 'Dringlichkeit: – → Hoch'];
    await waitFor(() => expect(what()).toEqual(lines));
    expect(screen.queryByTestId('task.history.error')).toBeNull();
    // a live change whose read fails: said above the entries shown before
    t.client.on(PATH, refuse);
    act(() => putTasks(t.store, [taskRow(t, { number: 7, state: 'closed' }) as TaskRow]));
    expect(await screen.findByTestId('task.history.more-failed')).toBeInTheDocument();
    expect(what()).toEqual(lines);
    t.client.on(PATH, answer([]));
    fireEvent.click(screen.getByTestId('task.history.more-failed.retry'));
    expect(await screen.findByTestId('task.history.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('task.history.more-failed')).toBeNull();
  });

  it('shows the ten newest entries; the link names the number of the hub and leads to the full list', async () => {
    const t = await world();
    const entries = urgencies(t, 130);
    t.client.on(PATH, answer(entries));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry')).toHaveLength(10));
    // the newest change first
    expect(screen.getAllByTestId('task.history.what')[0]).toHaveTextContent('Urgency: Low → High');
    expect(screen.getAllByTestId('task.history.time')[0]!.querySelector('time')).toHaveAttribute(
      'dateTime',
      entries[0]!.at,
    );
    const all = screen.getByTestId('task.history.overview.show-all');
    expect(all).toHaveTextContent('130');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/history`);
  });

  it('leads to the rest of a short history whose first page the hub cut (its events are large)', async () => {
    const t = await world();
    const entries = urgencies(t, 8);
    t.client.on(PATH, () => ({ entries: entries.slice(0, 3), next_before: 'c1', total: 8 }));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    expect(await screen.findByTestId('task.history.overview.show-all')).toHaveTextContent(/^Show all 8$/);
    expect(screen.getAllByTestId('task.history.entry')).toHaveLength(3);
  });

  it('says "more than" the number the hub counts to', async () => {
    const t = await world();
    t.client.on(PATH, answer(urgencies(t, 30), 10_001));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    expect(await screen.findByTestId('task.history.overview.show-all')).toHaveTextContent(
      /^Show all, more than 10,000$/,
    );
  });

  it('shows at most ten changes of an entry, with a link to the page that shows them all', async () => {
    const t = await world();
    const ids = Array.from({ length: 12 }, (_, index) => `2925be74-42cf-7111-8e3a-0000000000${10 + index}`);
    const values = Object.fromEntries(ids.map((id) => [id, 'x']));
    putEvents(t.store, t.wg, [sealed(t, 11, 11, 'task.fields', { values, labels: [] })]);
    t.client.on(PATH, answer([ofEvent(11)]));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(what()).toHaveLength(10));
    const more = screen.getByTestId('task.history.changes');
    expect(more).toHaveTextContent('Show all changes');
    expect(more).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/history`);
    cleanup();
    showAll(t);
    await waitFor(() => expect(what()).toHaveLength(12));
    expect(screen.queryByTestId('task.history.changes')).toBeNull();
  });

  it('reads the full list on for a search over who and what, one page at a time', async () => {
    const t = await world();
    t.client.on(PATH, answer(urgencies(t, 230)));
    showAll(t);
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry').length).toBeGreaterThan(10));
    expect(screen.getByTestId('task.history.page.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=history`);
    // only the oldest entry, on the third page, has a value that was not recorded
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search the history' }), {
      target: { value: 'not recorded' },
    });
    // no loaded entry matches: the end of the list is in view and asks for one page after the other
    const pages = () => t.client.of(PATH).map((call) => new URLSearchParams(call.target.split('?')[1]).get('before'));
    for (const page of ['100', '200'])
      await waitFor(() => {
        if (!pages().includes(page)) readOn('task.history.page.rows');
        expect(pages()).toContain(page);
      });
    await waitFor(() => expect(what()).toEqual(['Urgency: not recorded → Low']));
    expect(pages()).toEqual([null, '100', '200']);
  });

  it('says a failed further page above the entries of the full list and reads it again', async () => {
    const t = await world();
    const page = answer(urgencies(t, 130));
    let fail = false;
    t.client.on(PATH, (body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return page(body, target);
    });
    showAll(t);
    await waitFor(() => expect(screen.getAllByTestId('task.history.entry').length).toBeGreaterThan(10));
    expect(screen.queryByTestId('task.history.more-failed')).toBeNull();
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.history.page.rows'));
    fail = true;
    await waitFor(() => readOn('task.history.page.rows'));
    expect(await screen.findByTestId('task.history.more-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('task.history.entry').length).toBeGreaterThan(10);
    fail = false;
    fireEvent.click(screen.getByTestId('task.history.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.history.more-failed')).toBeNull());
    expect(t.client.of(PATH).at(-1)!.target).toContain('before=100');
    expect(screen.getByTestId('task.history.page.rows')).toHaveAttribute('data-total', '130');
  });

  it('drops a reading that answers after the task moved to another workgroup', async () => {
    const t = await world();
    const answers: ((value: unknown) => void)[] = [];
    t.client.on(PATH, () => new Promise((resolve) => answers.push(resolve)));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(answers).toHaveLength(1));
    // the task moves while the first reading runs: a new reading starts, the first one's answer changes nothing
    act(() => putTasks(t.store, [taskRow(t, { number: 7, wg_id: 'moved' }) as TaskRow]));
    await waitFor(() => expect(answers).toHaveLength(2));
    await act(async () => answers[0]!({ entries: [ofRow(row(t, 1, 'task.close', {}))], next_before: null, total: 1 }));
    expect(screen.getByTestId('task.history.loading')).toBeInTheDocument();
    await act(async () => answers[1]!({ entries: [], next_before: null, total: 0 }));
    // the second reading's answer: nothing recorded, not the first reading's close
    expect(await screen.findByTestId('task.history.empty')).toBeInTheDocument();
  });

  it('says when nothing was recorded, reads without the organization log and waits for the task row', async () => {
    const t = await world();
    t.client.on(PATH, answer([]));
    const first = mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    expect(await screen.findByTestId('task.history.empty')).toBeInTheDocument();
    first.view.unmount();

    // an organization the store holds no log of: authors are read as persons
    t.client.on(PATH, answer([ofEvent(10)]));
    putEvents(t.store, t.wg, [sealed(t, 10, 10, 'task.meta', { title: 'Alpha' })]);
    const second = mount(t, <HistoryTab orgId={STRANGER} taskId={TASK} />);
    await waitFor(() => expect(what()).toEqual(['Title: – → Alpha']));
    expect(screen.queryByTestId('task.history.by-agent')).toBeNull();
    second.view.unmount();

    // a task the store does not hold yet: no reading until its row arrives
    const path = `GET /v1/tasks/${THIRD}/history`;
    t.client.on(path, answer([]));
    mount(t, <HistoryTab orgId={t.org} taskId={THIRD} />);
    await act(async () => undefined);
    expect(screen.getByTestId('task.history.loading')).toBeInTheDocument();
    expect(t.client.of(path)).toHaveLength(0);
    act(() => putTasks(t.store, [taskRow(t, { task_id: THIRD }) as TaskRow]));
    expect(await screen.findByTestId('task.history.empty')).toBeInTheDocument();
    expect(t.client.of(path)).toHaveLength(1);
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
    const entries = [
      ofRow(row(t, 2, 'task.unlink', { kind: 'relates', other_task_id: THIRD, direction: 'out' })),
      ofRow(row(t, 1, 'task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'in' })),
    ];
    t.client.on(PATH, answer(entries));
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
    const entries = [
      ofRow(row(t, 1, 'task.create', { captured: true })),
      ofRow(row(t, 2, 'task.fields', { status: 'inProgress', status_id: WORK_STATUS }), { status: 'todo' }),
      ofRow(row(t, 3, 'task.fields', { status_id: NAMELESS }), { status: 'inProgress', status_id: WORK_STATUS }),
      ofRow(row(t, 4, 'task.fields', { status: 'completed', status_id: null }), {
        status: 'inProgress',
        status_id: NAMELESS,
      }),
    ].reverse(); // the hub answers the newest first
    t.client.on(PATH, answer(entries));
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

  async function ruled(on: boolean | null, named: boolean, prepare: (t: TaskWorld) => void = () => undefined) {
    cleanup();
    const t = await world();
    setSwitch(t.store, on);
    if (named)
      putSealed(t.store, t.org, [orgSealed(t.org, 50, 'rule.profile', RULE, { name: 'Close finished epics' })]);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    prepare(t);
    const hub = { actor_id: null, actor_kind: 'hub' };
    const entries = [
      ofRow(row(t, 1, 'task.create', { captured: true })),
      ofRow(row(t, 2, 'task.fields', { status: 'completed', rule_id: RULE, run_id: RUN }, hub), { status: 'todo' }),
      ofRow(row(t, 3, 'task.close', {}, { actor_id: null, actor_kind: 'platform' }), { status: 'completed' }),
    ].reverse(); // the hub answers the newest first
    t.client.on(PATH, answer(entries));
    mount(t, <HistoryTab orgId={t.org} taskId={TASK} />);
    await waitFor(() => expect(screen.getByTestId('task.history.list')).toBeInTheDocument());
    return { t, who: who() };
  }

  it('by its sealed name while the switch is on, and reads the names of the rules shown alone', async () => {
    const { t, who: shown } = await ruled(true, true);
    expect(shown).toContain('Rule “Close finished epics”');
    // the close without a rule stays the platform's
    expect(shown).toContain('The platform');
    await waitFor(() =>
      expect(
        t.client
          .of(`GET /v1/scopes/${t.org}/events`)
          .some((call) => call.target.includes(`kinds=rule.profile&ref=${RULE}`)),
      ).toBe(true),
    );
  });

  const nameReads = (t: TaskWorld) =>
    t.client.of(`GET /v1/scopes/${t.org}/events`).filter((call) => call.target.includes('kinds=rule.profile'));

  it('as "A rule" for a reader who is no member of the organization, whose names are not read', async () => {
    const { t, who: shown } = await ruled(true, true, (w) =>
      w.store.update('me', (me) => ({ ...me, userId: STRANGER_ID })),
    );
    expect(shown).toContain('A rule');
    expect(shown).not.toContain('Rule “Close finished epics”');
    expect(nameReads(t)).toEqual([]);
  });

  it('as "A rule" when the names cannot be read, the history itself stays', async () => {
    const { t } = await ruled(true, false, (w) =>
      w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
        throw new HubError('unavailable', 503);
      }),
    );
    await waitFor(() => expect(nameReads(t)).not.toEqual([]));
    await act(async () => undefined);
    expect(who()).toContain('A rule');
    expect(screen.queryByTestId('task.history.error')).toBeNull();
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
