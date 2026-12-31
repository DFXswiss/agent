// U-WEB-ui-urgency-hold (ADR-1148 section 7): the pause of a task by its urgency in the web client - the line of the
// task page beside the model switch (the hub's hold with its figure, or that none is measured), the line of "My
// subscriptions" (the hub's count per organization, each a link to its paused tasks, and the thresholds), the state of
// a held task on its card with the next step "urgency" - and nothing of it while the feature `urgency_quota_pause` is
// off. Every number is the hub's.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n, formatClock, localTimeZone } from '../../src/core/i18n';
import { isAttentionRow, putAttention } from '../../src/core/store/slices/attention';
import { setConfig } from '../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { frames, putTasks, putUrgencyHold } from '../../src/core/store/slices/tasks';
import { urgencyHolds } from '../../src/core/urgency/hold';
import { useStore } from '../../src/ui/hooks/useStore';
import { I18nProvider } from '../../src/ui/i18n';
import { useAppEnv } from '../../src/ui/shell/context';
import { Actions } from '../../src/ui/screens/home/Actions';
import { AgentStateLine } from '../../src/ui/screens/home/AgentStateLine';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { UrgencyHoldsScreen } from '../../src/ui/screens/subscriptions/UrgencyHoldsScreen';
import { UrgencyHoldLine } from '../../src/ui/screens/task/UrgencyHoldLine';
import { UrgencyHoldsLine } from '../../src/ui/subscriptions/UrgencyHolds';
import { record } from '../core/attention/rows';
import { credWorld } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { answer, SUMMARY, variant } from '../core/subscriptions/answer';
import { sessionRow, taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { MEASURED, servedHold, servedHolds } from '../core/urgency/served';
import { mount } from './chat-world';
import { explained } from './explained';

// the hub's name of the switch (`src/agent_hub/features.json`), written out: the client must ask for exactly it
const switched = (t: Pick<TaskWorld, 'store'>, on: boolean) =>
  setConfig(t.store, { features: { urgency_quota_pause: on } } as unknown as PlatformConfig);

const clock = (value: string) =>
  formatClock(Date.parse(value), { locale: 'en', timeZone: localTimeZone(), now: Date.now() });

/** The line with the task row as the page has it: the store's, which the live frames replace. */
function Live({ task }: { readonly task: string }) {
  const { app } = useAppEnv();
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  return row === null ? null : <UrgencyHoldLine row={row} />;
}

describe('the line of the task page', () => {
  it('names the hold the hub gives: urgency, figure with its time, threshold, and how the pause ends', async () => {
    const t = await taskWorld();
    const row = taskRow(t);
    switched(t, true);
    putUrgencyHold(t.store, row.task_id, servedHold());
    mount(t, [{ path: '/t', element: <UrgencyHoldLine row={row} /> }], '/t');
    const line = screen.getByTestId('task.urgency-hold');
    expect(line).toHaveTextContent(
      "Paused by its urgency “Normal”: the organization's free Claude subscription quota is 4.5% (as of " +
        `${clock(MEASURED)}); the threshold of this urgency is 6%. It continues by itself.`,
    );
    expect(explained('task.urgency-hold.info')).toBe(
      'The task continues once the figure is at 6% or above and the pause has lasted at least 15 minutes. A higher ' +
        'urgency lifts the pause at once when the figure reaches its threshold; “Urgent” always does.',
    );
    expect(line).toHaveAttribute('data-urgency', 'normal');
    expect(line).toHaveAttribute('data-variant', 'general');
    expect(line).toHaveAttribute('data-measured', 'true');
    // the hub names the task's current urgency and its threshold, also when it changed during the hold: the line
    // states the threshold and never calls the figure "below" it (a hold stands for its minimum time also above it)
    act(() => putUrgencyHold(t.store, row.task_id, servedHold({ urgency: 'low', threshold: 10 })));
    expect(screen.getByTestId('task.urgency-hold')).toHaveTextContent(
      /“Low”: the organization's free Claude subscription quota is 4\.5% \(as of [^)]+\); the threshold of this urgency is 10%\. It continues by itself\./,
    );
    expect(explained('task.urgency-hold.info')).toContain('once the figure is at 10% or above');
    // without a measured figure it says so; a session on Fable is held by the Fable quota
    act(() => putUrgencyHold(t.store, row.task_id, servedHold({ figure: null, urgency: 'low', threshold: 10 })));
    expect(screen.getByTestId('task.urgency-hold')).toHaveTextContent(
      /^Paused by its urgency “Low”: the organization's free Claude subscription quota is not measured right now; the threshold of this urgency is 10%\. It continues by itself\./,
    );
    expect(screen.getByTestId('task.urgency-hold')).toHaveAttribute('data-measured', 'false');
    act(() => putUrgencyHold(t.store, row.task_id, servedHold({ variant: 'fable', urgency: 'high', threshold: 3 })));
    expect(screen.getByTestId('task.urgency-hold')).toHaveTextContent(
      /^Paused by its urgency “High”: the organization's free Fable quota is 4\.5%/,
    );
    // a session of the second agent program is held by the quota of that program, with the same line
    act(() => putUrgencyHold(t.store, row.task_id, servedHold({ variant: 'openai', urgency: 'high', threshold: 3 })));
    expect(screen.getByTestId('task.urgency-hold')).toHaveTextContent(
      /^Paused by its urgency “High”: the organization's free ChatGPT subscription quota is 4\.5%/,
    );
    expect(screen.getByTestId('task.urgency-hold')).toHaveAttribute('data-variant', 'openai');
    // a malformed hold is none; and none at all
    act(() => putUrgencyHold(t.store, row.task_id, servedHold({ urgency: 'urgent' })));
    expect(screen.queryByTestId('task.urgency-hold')).toBeNull();
    act(() => putUrgencyHold(t.store, row.task_id, null));
    expect(screen.queryByTestId('task.urgency-hold')).toBeNull();
  });

  it('speaks German', async () => {
    const t = await taskWorld();
    const row = taskRow(t);
    switched(t, true);
    putUrgencyHold(t.store, row.task_id, servedHold({ figure: null }));
    mount(t, [{ path: '/t', element: <UrgencyHoldLine row={row} /> }], '/t', 'de');
    expect(screen.getByTestId('task.urgency-hold')).toHaveTextContent(
      /^Pausiert wegen der Dringlichkeit „Normal“: Das freie Claude-Abo-Kontingent der Organisation ist gerade nicht gemessen; die Schwelle dieser Dringlichkeit ist 6 %\. Die Aufgabe geht von selbst weiter\.$/,
    );
    // German sets a no-break space before the percent sign
    expect(explained('task.urgency-hold.info')).toBe(
      'Die Aufgabe geht weiter, sobald der Wert bei 6\u00a0% oder darüber liegt und die Pause mindestens 15 Minuten ' +
        'gedauert hat. Eine höhere Dringlichkeit hebt die Pause sofort auf, wenn der Wert ihre Schwelle erreicht; ' +
        '„Dringend“ immer.',
    );
    act(() => putUrgencyHold(t.store, row.task_id, servedHold({ figure: null, variant: 'openai' })));
    expect(screen.getByTestId('task.urgency-hold')).toHaveTextContent(
      /^Pausiert wegen der Dringlichkeit „Normal“: Das freie ChatGPT-Abo-Kontingent der Organisation ist gerade nicht gemessen;/,
    );
  });

  it('reads the task again when its urgency changes and the hold stands: the line names the new threshold', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { urgency: 'normal' });
    switched(t, true);
    putTasks(t.store, [row]);
    putUrgencyHold(t.store, row.task_id, servedHold());
    // the hub's answer after a raise to `high` whose threshold the figure does not reach: the hold stands
    t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({
      task: { ...row, urgency: 'high' },
      sessions: [],
      urgency_hold: servedHold({ urgency: 'high', threshold: 3 }),
    }));
    mount(t, [{ path: '/t', element: <Live task={row.task_id} /> }], '/t');
    expect(screen.getByTestId('task.urgency-hold')).toHaveAttribute('data-urgency', 'normal');
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(0);
    // the live `task` frame of `PUT /fields`: the urgency changed, the task's state and `state_at` did not
    act(() => putTasks(t.store, [{ ...row, urgency: 'high' }]));
    expect(await screen.findByText(/the threshold of this urgency is 3%/)).toBeVisible();
    expect(screen.getByTestId('task.urgency-hold')).toHaveAttribute('data-urgency', 'high');
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(1);
  });

  it('reads the task again when its attention record changes: a released hold disappears', async () => {
    const t = await taskWorld();
    const row = taskRow(t);
    switched(t, true);
    putTasks(t.store, [row]);
    putUrgencyHold(t.store, row.task_id, servedHold());
    const held = record(row.task_id, { category: 'blocked', reason: 'urgency_hold', ref_kind: 'session', seq: 4 });
    putAttention(t.store, row.org_id, held);
    // the hub released the hold of a session held while idle: it stays `suspended`, no state of the page changes
    t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({ task: row, sessions: [], urgency_hold: null }));
    mount(t, [{ path: '/t', element: <Live task={row.task_id} /> }], '/t');
    expect(screen.getByTestId('task.urgency-hold')).toBeVisible();
    // the live `attention` frame of the record the hub derived with the release
    act(() => putAttention(t.store, row.org_id, { ...held, category: 'done', reason: 'unstarted', seq: 5 }));
    await waitFor(() => expect(screen.queryByTestId('task.urgency-hold')).toBeNull());
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(1);
  });

  // an open question stays above the hold (`needs_decision/question` before and after, ADR-076 rule 3a) and a session
  // held while idle stays `suspended`: the live `session` frame the hub sends with every hold that begins or ends is
  // the moment, although its row and newest transition are the same as before
  const asking = (task: string) =>
    record(task, { category: 'needs_decision', reason: 'question', ref_kind: 'operation', seq: 4 });
  const sessionFrame = (t: TaskWorld, session: string) => {
    const apply = frames.session;
    if (apply === undefined) throw new Error('the tasks slice applies no session frame');
    act(() =>
      apply(
        t.store,
        { session: sessionRow(t, { session_id: session, state: 'suspended' }), transition: null },
        Date.now(),
      ),
    );
  };

  it('reads the task again on a frame of its main session: a hold that begins under an open question shows', async () => {
    const t = await taskWorld();
    const main = '0190f000-0000-7000-8000-0000000000a1';
    const row = taskRow(t, { state: 'idle', main_session_id: main });
    switched(t, true);
    putTasks(t.store, [row]);
    putAttention(t.store, row.org_id, asking(row.task_id));
    t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({ task: row, sessions: [], urgency_hold: servedHold() }));
    mount(t, [{ path: '/t', element: <Live task={row.task_id} /> }], '/t');
    expect(screen.queryByTestId('task.urgency-hold')).toBeNull();
    // a frame of another session reads nothing
    sessionFrame(t, '0190f000-0000-7000-8000-0000000000a2');
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(0);
    sessionFrame(t, main);
    expect(await screen.findByTestId('task.urgency-hold')).toBeVisible();
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(1);
    expect(t.store.getState().attention.rows[row.task_id]?.reason).toBe('question');
  });

  it('reads the task again on a frame of its main session: a hold released under an open question goes', async () => {
    const t = await taskWorld();
    const main = '0190f000-0000-7000-8000-0000000000a1';
    const row = taskRow(t, { state: 'idle', main_session_id: main });
    switched(t, true);
    putTasks(t.store, [row]);
    putUrgencyHold(t.store, row.task_id, servedHold());
    putAttention(t.store, row.org_id, asking(row.task_id));
    t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({ task: row, sessions: [], urgency_hold: null }));
    mount(t, [{ path: '/t', element: <Live task={row.task_id} /> }], '/t');
    expect(screen.getByTestId('task.urgency-hold')).toBeVisible();
    sessionFrame(t, main);
    await waitFor(() => expect(screen.queryByTestId('task.urgency-hold')).toBeNull());
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(1);
    // the read itself is no frame: it reads nothing again
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(1);
  });

  it('keeps what it shows when the read fails', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { urgency: 'normal' });
    switched(t, true);
    putTasks(t.store, [row]);
    putUrgencyHold(t.store, row.task_id, servedHold());
    t.client.on(`GET /v1/tasks/${row.task_id}`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, [{ path: '/t', element: <Live task={row.task_id} /> }], '/t');
    act(() => putTasks(t.store, [{ ...row, urgency: 'high' }]));
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(1));
    expect(screen.getByTestId('task.urgency-hold')).toHaveAttribute('data-urgency', 'normal');
  });

  it('reads nothing again while the feature is off', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { urgency: 'normal' });
    switched(t, false);
    putTasks(t.store, [row]);
    t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({ task: row, sessions: [] }));
    mount(t, [{ path: '/t', element: <Live task={row.task_id} /> }], '/t');
    act(() => putTasks(t.store, [{ ...row, urgency: 'high' }]));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(t.client.of(`GET /v1/tasks/${row.task_id}`)).toHaveLength(0);
  });

  it('shows nothing while the feature is off, also when a hold is stored', async () => {
    const t = await taskWorld();
    const row = taskRow(t);
    putUrgencyHold(t.store, row.task_id, servedHold());
    mount(t, [{ path: '/t', element: <UrgencyHoldLine row={row} /> }], '/t');
    expect(screen.queryByTestId('task.urgency-hold')).toBeNull();
    act(() => switched(t, false));
    expect(screen.queryByTestId('task.urgency-hold')).toBeNull();
    act(() => switched(t, true));
    expect(screen.getByTestId('task.urgency-hold')).toBeVisible();
  });
});

const ORG = '0190f000-0000-7000-8000-0000000000e1';
const OTHER = '0190f000-0000-7000-8000-0000000000e2';

/** A verified `org.profile` with the organization's name (what the pulled profiles give). */
const named = (org: string, name: string): EventEntry => ({
  org,
  scopeId: org,
  scopeSeq: 1,
  receivedAt: null,
  event: { header: { kind: 'org.profile' } },
  status: 'verified',
  code: null,
  header: { kind: 'org.profile' },
  body: { name },
});

describe('the facts of the card "Model availability" of "My subscriptions"', () => {
  it('shows the count per organization the hub gives, each a link to its paused tasks, and the thresholds', async () => {
    const t = await taskWorld();
    switched(t, true);
    putEvents(t.store, ORG, [named(ORG, 'Acme')]);
    const holds = urgencyHolds(
      servedHolds({
        orgs: [
          { org_id: ORG, held: 2 },
          { org_id: OTHER, held: 1 },
        ],
      }),
    );
    mount(t, [{ path: '/s', element: <UrgencyHoldsLine holds={holds} /> }], '/s');
    const line = screen.getByTestId('subscriptions.urgency');
    // two facts of the card "Model availability", no paragraph
    expect(line.tagName).toBe('DL');
    expect(line).toHaveTextContent(
      'Paused by urgencyAcme: 2 · Organization: 1Pause thresholdsBelow 10% free (urgency low), 6% (normal) or 3% ' +
        '(high); urgent tasks never pause',
    );
    const links = screen.getAllByTestId('subscriptions.urgency.org');
    expect(links.map((link) => link.getAttribute('href'))).toEqual([
      `/o/${ORG}?show=paused`,
      `/o/${OTHER}?show=paused`,
    ]);
    expect(links.map((link) => link.getAttribute('data-held'))).toEqual(['2', '1']);
    // ten organizations and fewer: no way to more
    expect(screen.queryByTestId('subscriptions.urgency.first.show-all')).toBeNull();
  });

  it('names at most ten organizations in the line and leads to the list page of all of them (calm pages, C3)', async () => {
    const t = await taskWorld();
    switched(t, true);
    // eleven and twelve organizations in the hub's order (the most held first)
    const orgs = (count: number) =>
      Array.from({ length: count }, (_, index) => ({
        org_id: `0190f000-0000-7000-8000-${String(index + 1).padStart(12, '0')}`,
        held: count - index,
      }));
    mount(
      t,
      [{ path: '/s', element: <UrgencyHoldsLine holds={urgencyHolds(servedHolds({ orgs: orgs(12) }))} /> }],
      '/s',
    );
    const line = screen.getByTestId('subscriptions.urgency');
    const inLine = within(line).getAllByTestId('subscriptions.urgency.org');
    expect(inLine.map((link) => link.getAttribute('data-held'))).toEqual([
      '12',
      '11',
      '10',
      '9',
      '8',
      '7',
      '6',
      '5',
      '4',
      '3',
    ]);
    const all = screen.getByTestId('subscriptions.urgency.first.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', '/subscriptions/paused');
  });

  it("shows the hub's number of organizations when the answer names the first ten alone", async () => {
    const t = await taskWorld();
    switched(t, true);
    const orgs = Array.from({ length: 10 }, (_, index) => ({
      org_id: `0190f000-0000-7000-8000-${String(index + 1).padStart(12, '0')}`,
      held: 1,
    }));
    const holds = urgencyHolds(servedHolds({ orgs, orgs_total: 137, next_before: 'WzEsMl0' }));
    mount(t, [{ path: '/s', element: <UrgencyHoldsLine holds={holds} /> }], '/s');
    expect(screen.getAllByTestId('subscriptions.urgency.org')).toHaveLength(10);
    expect(screen.getByTestId('subscriptions.urgency.first.show-all')).toHaveTextContent('Show all 137');
  });

  it('shows the way to the rest from the eleventh organization on', async () => {
    const t = await taskWorld();
    switched(t, true);
    const orgs = (count: number) =>
      Array.from({ length: count }, (_, index) => ({
        org_id: `0190f000-0000-7000-8000-${String(index + 1).padStart(12, '0')}`,
        held: 1,
      }));
    mount(
      t,
      [{ path: '/s', element: <UrgencyHoldsLine holds={urgencyHolds(servedHolds({ orgs: orgs(10) }))} /> }],
      '/s',
    );
    expect(screen.getAllByTestId('subscriptions.urgency.org')).toHaveLength(10);
    expect(screen.queryByTestId('subscriptions.urgency.first.show-all')).toBeNull();
    const u = await taskWorld();
    switched(u, true);
    mount(
      u,
      [{ path: '/e', element: <UrgencyHoldsLine holds={urgencyHolds(servedHolds({ orgs: orgs(11) }))} /> }],
      '/e',
      'de',
    );
    expect(screen.getByTestId('subscriptions.urgency.first.show-all')).toHaveTextContent('Alle 11 anzeigen');
  });

  it('has a list page that reads the organizations page by page while the feature is on', async () => {
    const t = await taskWorld();
    switched(t, true);
    putEvents(t.store, ORG, [named(ORG, 'Zebra')]);
    putEvents(t.store, OTHER, [named(OTHER, 'Acme')]);
    const targets: string[] = [];
    t.client.on('GET /v1/me/subscriptions/summary', (_body, target) => {
      targets.push(target);
      return {
        at: '2026-12-01T09:30:00.000Z',
        general: null,
        fable: null,
        part: 'urgency_holds',
        entries: [
          { org_id: ORG, held: 7 },
          { org_id: OTHER, held: 2 },
          { org_id: OTHER, held: 0 },
        ],
        next_before: null,
        total: 2,
      };
    });
    mount(t, [{ path: '/subscriptions/paused', element: <UrgencyHoldsScreen /> }], '/subscriptions/paused');
    const links = await screen.findAllByTestId('subscriptions.urgency.org');
    expect(links.map((link) => link.getAttribute('data-held'))).toEqual(['7', '2']);
    expect(links[0]).toHaveTextContent('Zebra: 7');
    expect(links[0]).toHaveAttribute('href', `/o/${ORG}?show=paused`);
    expect(targets[0]).toBe('/v1/me/subscriptions/summary?part=urgency_holds&limit=100');
    expect(screen.getByTestId('subscriptions.paused.back')).toHaveAttribute('href', '/subscriptions');
    // the names are sealed: the browser orders by them
    fireEvent.change(screen.getByTestId('subscriptions.paused.sort'), { target: { value: 'name' } });
    const held = () => screen.getAllByTestId('subscriptions.urgency.org').map((link) => link.dataset.held);
    await waitFor(() => expect(held()).toEqual(['2', '7']));
  });

  it('orders by name only once the last page is read, also when that page is late or fails', async () => {
    const t = await taskWorld();
    switched(t, true);
    putEvents(t.store, ORG, [named(ORG, 'Zebra')]);
    putEvents(t.store, OTHER, [named(OTHER, 'Acme')]);
    const third = '0190f000-0000-7000-8000-0000000000e3';
    const part = (entries: unknown[], next: string | null) => ({
      at: '2026-12-01T09:30:00.000Z',
      general: null,
      fable: null,
      part: 'urgency_holds',
      entries,
      next_before: next,
      total: 3,
    });
    const waiting: { fail: () => void; answer: () => void }[] = [];
    t.client.on('GET /v1/me/subscriptions/summary', (_body, target) =>
      target.includes('before=')
        ? new Promise((resolve, reject) =>
            waiting.push({
              fail: () => reject(new HubError('not_found', 404)),
              answer: () => resolve(part([{ org_id: third, held: 1 }], null)),
            }),
          )
        : part(
            [
              { org_id: ORG, held: 7 },
              { org_id: OTHER, held: 2 },
            ],
            'c1',
          ),
    );
    mount(t, [{ path: '/subscriptions/paused', element: <UrgencyHoldsScreen /> }], '/subscriptions/paused?sort=name');
    const held = () => screen.getAllByTestId('subscriptions.urgency.org').map((link) => link.dataset.held);
    // the second page is late: the order of the hub, and the page says that the chosen one follows
    await waitFor(() => expect(waiting).toHaveLength(1));
    expect(held()).toEqual(['7', '2']);
    expect(screen.getByTestId('subscriptions.paused.sort')).toHaveValue('name');
    expect(screen.getByTestId('subscriptions.paused.reading')).toHaveTextContent('once the whole list is loaded');
    // it fails: no order over a part of the list
    await act(async () => waiting[0]!.fail());
    fireEvent.click(await screen.findByTestId('subscriptions.paused.rows.retry'));
    expect(held()).toEqual(['7', '2']);
    expect(screen.getByTestId('subscriptions.paused.reading')).toBeVisible();
    await waitFor(() => expect(waiting).toHaveLength(2));
    await act(async () => waiting[1]!.answer());
    await waitFor(() => expect(held()).toEqual(['2', '1', '7']));
    expect(screen.queryByTestId('subscriptions.paused.reading')).toBeNull();
  });

  it('keeps the organizations and says so when they could not be read again', async () => {
    const t = await taskWorld();
    switched(t, true);
    let failing = false;
    t.client.on('GET /v1/me/subscriptions/summary', () => {
      if (failing) throw new HubError('not_found', 404);
      return {
        at: '2026-12-01T09:30:00.000Z',
        general: null,
        fable: null,
        part: 'urgency_holds',
        entries: [{ org_id: ORG, held: 7 }],
        next_before: null,
        total: 1,
      };
    });
    mount(t, [{ path: '/subscriptions/paused', element: <UrgencyHoldsScreen /> }], '/subscriptions/paused');
    await screen.findByTestId('subscriptions.urgency.org');
    failing = true;
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(await screen.findByTestId('subscriptions.paused.failed')).toHaveAttribute('data-code', 'not_found');
    expect(screen.getByTestId('subscriptions.urgency.org')).toBeVisible();
  });

  it('has no list page and reads nothing while the feature is off', async () => {
    const t = await taskWorld();
    switched(t, false);
    mount(t, [{ path: '/subscriptions/paused', element: <UrgencyHoldsScreen /> }], '/subscriptions/paused');
    expect(screen.getByTestId('subscriptions.paused.not-available')).toBeInTheDocument();
    expect(t.client.of('GET /v1/me/subscriptions/summary')).toHaveLength(0);
  });

  it('says none when the hub counts no organization, in German too', async () => {
    const t = await taskWorld();
    switched(t, true);
    mount(
      t,
      [{ path: '/s', element: <UrgencyHoldsLine holds={urgencyHolds(servedHolds({ orgs: [] }))} /> }],
      '/s',
      'de',
    );
    expect(screen.getByTestId('subscriptions.urgency')).toHaveTextContent(
      'Wegen Dringlichkeit pausiertkeinePausenschwellenUnter 10 % frei (Dringlichkeit niedrig), 6 % (normal) oder ' +
        '3 % (hoch); dringende Aufgaben pausieren nie',
    );
    expect(screen.queryByTestId('subscriptions.urgency.org')).toBeNull();
  });

  it('shows nothing while the feature is off or the hub names no holds', async () => {
    const t = await taskWorld();
    mount(t, [{ path: '/s', element: <UrgencyHoldsLine holds={urgencyHolds(servedHolds())} /> }], '/s');
    expect(screen.queryByTestId('subscriptions.urgency')).toBeNull();
    const u = await taskWorld();
    switched(u, true);
    mount(u, [{ path: '/n', element: <UrgencyHoldsLine holds={null} /> }], '/n');
    expect(screen.queryByTestId('subscriptions.urgency')).toBeNull();
  });

  it('stands on the page with the summary that names the holds', async () => {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    switched(t, true);
    const now = T0 + 10 * 60_000;
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], shared: [] }));
    t.client.on(SUMMARY, () => ({ ...answer(now, variant(now, [])), urgency_holds: servedHolds() }));
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    expect(await screen.findByTestId('subscriptions.urgency')).toHaveTextContent(
      /^Paused by urgencyOrganization: 2Pause thresholds/,
    );
  });

  it('takes the holds of the other variant read when the shown read names none (SUB-VARIANT)', async () => {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    switched(t, true);
    const now = T0 + 10 * 60_000;
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], shared: [] }));
    // the holds belong to no variant: here only the read of the variant behind the shown one names them
    t.client.on(SUMMARY, (_body: unknown, target: string) => {
      const body = answer(now, variant(now, []));
      return target.includes('variant=fable') ? { ...body, urgency_holds: servedHolds() } : body;
    });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    expect(await screen.findByTestId('subscriptions.urgency')).toHaveTextContent(
      /^Paused by urgencyOrganization: 2Pause thresholds/,
    );
    expect(t.client.of(SUMMARY).some((call) => call.target.includes('variant=general'))).toBe(true);
  });
});

describe('the card of a held task', () => {
  it('shows the state "Paused" with the reason, and the next step says how the pause ends', async () => {
    const EN = createI18n('en');
    const DE = createI18n('de');
    const held = record('t', { category: 'blocked', reason: 'urgency_hold', ref_kind: 'session', ref_id: null });
    expect(held.next_action).toBe('urgency');
    // the hub's record is taken: its next step is one of the closed list
    expect(isAttentionRow(held)).toBe(true);
    render(
      <I18nProvider value={EN}>
        <AgentStateLine attention={held} now={Date.parse(MEASURED)} testId="card" />
      </I18nProvider>,
    );
    expect(screen.getByTestId('card.state')).toHaveTextContent(
      /Paused.*Paused by its urgency – the organization's free subscription quota is low/,
    );
    expect(DE.t('attention.reason.urgency_hold')).toBe(
      'Pausiert wegen ihrer Dringlichkeit – das freie Abo-Kontingent der Organisation ist knapp',
    );
    const t = await taskWorld();
    const row = taskRow(t);
    mount(
      t,
      [{ path: '/a', element: <Actions org={t.org} task={row} row={held} action="urgency" assign={false} owner /> }],
      '/a',
    );
    expect(screen.getByTestId('attention.urgency')).toHaveTextContent(
      'Continues by itself once the free subscription quota is enough for its urgency, after a pause of at least 15 ' +
        'minutes. A higher urgency on the task lifts the pause at once if the quota is enough for it, and “Urgent” ' +
        'always does.',
    );
    expect(DE.t('attention.urgency.hint')).toBe(
      'Geht von selbst weiter, sobald das freie Abo-Kontingent für die Dringlichkeit reicht, frühestens nach 15 ' +
        'Minuten Pause. Eine höhere Dringlichkeit in der Aufgabe hebt die Pause sofort auf, wenn das Kontingent für ' +
        'sie reicht, „Dringend“ immer.',
    );
  });
});
