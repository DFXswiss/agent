// U-WEB-task-automation (ADR-906 sections 8 and 10; WM-15b): the automation of a task on its page - the newest offer of
// a rule to start an agent with its answers (the agent started first, the offer answered `taken` only after that; a
// failed start leaves the offer open, a failed answer after the start is offered again; a refusal said in words and the
// section read again), the newest five runs with their rules by name and the way to the full list, every state of the
// read in words, the section hidden for a reader outside the workgroup; and the full list of the runs read in pages by
// the cursor.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { receive } from '../../../src/core/store/slices/notifications';
import { putSession } from '../../../src/core/store/slices/tasks';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import type { WorkRow } from '../../../src/core/work/naming';
import { I18nProvider } from '../../../src/ui/i18n';
import { AutomationSection } from '../../../src/ui/screens/task/work/AutomationField';
import { RuleRunsScreen } from '../../../src/ui/screens/task/work/RuleRunsScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { putSealed, sealed } from '../../core/work/fixtures';
import { mountWork, workWorld, type WorkWorld } from '../work/world';
import { heard, held, named, stored, TASK } from './kit';
import { explained } from '../explained';
import { readOn, toEnd } from '../reach';

// the start of an agent (`startAgent` of the task page's "Start agent"): recorded and answered by the test; `posted`
// says whether its request went out before it failed (`onPosting`, awaited, the moment `POST /v1/tasks/{task}/prompts`
// goes; what it throws sends nothing), `device` stands for the device step before it, `sent` records each prompt sent
const starts = vi.hoisted(() => ({
  calls: [] as string[],
  sent: [] as string[],
  fail: null as unknown,
  order: [] as string[],
  posted: true,
  device: null as (() => void) | null,
  then: null as (() => void) | null,
}));
vi.mock('../../../src/core/tasks/tickets', async (original) => {
  const module = await original<typeof import('../../../src/core/tasks/tickets')>();
  return {
    ...module,
    startAgent: async (
      _context: unknown,
      _row: unknown,
      text: string,
      _onAssigning?: () => void,
      onPosting?: () => void | Promise<void>,
    ) => {
      starts.calls.push(text);
      starts.device?.();
      if (starts.posted) {
        await onPosting?.();
        starts.sent.push(text);
      }
      starts.then?.();
      if (starts.fail !== null) throw starts.fail;
      starts.order.push('start');
      return 'session-1';
    },
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  starts.calls = [];
  starts.sent = [];
  starts.fail = null;
  starts.order = [];
  starts.posted = true;
  starts.device = null;
  starts.then = null;
});

const RULE = '0190f000-0000-7000-8000-0000000e0001';
const OTHER_RULE = '0190f000-0000-7000-8000-0000000e0002';
const OFFER = '0190f000-0000-7000-8000-0000000e0101';
const SOMEONE = '0190f000-0000-7000-8000-0000000000ee';
const AT = '2026-12-23T08:00:00.000Z';
const runId = (n: number) => `0190f000-0000-7000-8000-0000000b${String(n).padStart(4, '0')}`;

const run = (n: number, over: Record<string, unknown> = {}) => ({
  run_id: runId(n),
  rule_id: n % 2 === 0 ? RULE : OTHER_RULE,
  rule_version: 1,
  task_id: TASK,
  trigger: 'children_done',
  outcome: 'done',
  depth: 0,
  at: AT,
  ...over,
});

const offer = (over: Record<string, unknown> = {}) => ({
  offer_id: OFFER,
  rule_id: RULE,
  run_id: runId(0),
  task_id: TASK,
  offered_to: null,
  created_at: AT,
  state: 'open',
  answered_by: null,
  answered_at: null,
  ...over,
});

async function world(fields: Record<string, unknown> = {}) {
  const t = await workWorld();
  named(t);
  putSealed(t.store, t.org, [sealed(t.org, 300, 'rule.profile', RULE, { name: 'Offer an agent' })]);
  const row = stored(t, { actions: ['start_agent'], ...fields }) as WorkRow;
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  // the task as the hub holds it (`GET /v1/tasks/{task}`): its actions and its sessions, as the test sets them
  const task = { row: { ...row } as Record<string, unknown>, sessions: [] as unknown[] };
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: task.row, sessions: task.sessions }));
  return { t, row, task };
}

const MAIN = '0190f000-0000-7000-8000-0000000c0001';
const LATER = '2026-12-23T09:00:00.000Z';
const EARLIER = '2026-12-23T07:00:00.000Z';

/** The task's main session as the hub names it, created at `created`. */
const mainSession = (t: WorkWorld, created: string) => ({
  session: {
    session_id: MAIN,
    task_id: TASK,
    org_id: t.org,
    wg_id: t.wg,
    device_id: null,
    state: 'requested',
    state_reason: null,
    estimate_ms: null,
    created_at: created,
    first_working_at: null,
    agent_path: null,
  },
  transitions: [],
});

/** A live `notification` frame of the task (`task.agent_offer` or `automation.notice`) for the reader. */
const frame = (t: WorkWorld, kind: string, n: number) => ({
  notification_id: `0190f000-0000-7000-8000-0000000d${String(n).padStart(4, '0')}`,
  kind,
  org_id: t.org,
  wg_id: t.wg,
  task_id: TASK,
  ref: null,
  detail: { rule_id: RULE, offer_id: OFFER },
  target: { kind: 'task', org: t.org, task: TASK },
  created_at: LATER,
  read_at: null,
});

/** The hub's offer and runs of the task, as the test sets them. */
function hub(t: WorkWorld, state: { offer: Record<string, unknown> | null; runs: unknown[]; next?: string | null }) {
  t.client.on(`GET /v1/tasks/${TASK}/offers`, () => ({
    offers: state.offer === null ? [] : [state.offer],
    next_before: null,
  }));
  t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, () => ({ runs: state.runs, next_before: state.next ?? null }));
}

const mount = (t: WorkWorld, row: WorkRow, writer = true) =>
  mountWork(t, <AutomationSection row={row} writer={writer} directory={EMPTY_DIRECTORY} />);

describe('the automation of a task on its page', () => {
  it('shows the open offer and the newest five runs with their rules by name, and the way to all runs', async () => {
    const { t, row } = await world();
    hub(t, {
      offer: offer(),
      runs: [0, 1, 2, 3, 4].map((n) => run(n, n === 1 ? { outcome: 'loop', depth: 2 } : {})),
      next: runId(4),
    });
    mount(t, row);
    await waitFor(() =>
      expect(screen.getByTestId('task.automation.offer.text')).toHaveTextContent(
        'The rule "Offer an agent" offers to start an agent on this task.',
      ),
    );
    expect(screen.getByTestId('task.automation.offer.to')).toHaveTextContent('Offered to whoever may write this task.');
    expect(screen.getByTestId('task.automation.offer.start')).toHaveTextContent('Start an agent');
    expect(screen.getByTestId('task.automation.offer.dismiss')).toHaveTextContent('Dismiss');
    const runs = screen.getAllByTestId('task.automation.run');
    expect(runs).toHaveLength(5);
    expect(within(runs[0]!).getByTestId('task.automation.run.rule')).toHaveTextContent('Rule "Offer an agent"');
    expect(within(runs[0]!).getByTestId('task.automation.run.rule')).toHaveAttribute(
      'href',
      `/o/${t.org}/settings/automation/rules/${RULE}`,
    );
    // a rule whose name is not sealed yet reads as one without a name
    expect(within(runs[1]!).getByTestId('task.automation.run.rule')).toHaveTextContent('Rule "Rule without a name"');
    expect(within(runs[1]!).getByTestId('task.automation.run.outcome')).toHaveTextContent(
      'Stopped: the rule already ran in this chain',
    );
    expect(within(runs[1]!).getByTestId('task.automation.run.depth')).toHaveTextContent('Step 2 of a chain of rules');
    const all = screen.getByTestId('task.automation.runs.all');
    expect(all).toHaveTextContent('Show all runs on this task');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/rule-runs`);
    // the newest offer alone and the first five runs; the names read to the start once
    expect(t.client.of(`GET /v1/tasks/${TASK}/offers`)[0]!.target).toBe(`/v1/tasks/${TASK}/offers?limit=1`);
    expect(t.client.of(`GET /v1/tasks/${TASK}/rule-runs`)[0]!.target).toBe(`/v1/tasks/${TASK}/rule-runs?limit=5`);
    await waitFor(() =>
      expect(
        t.client.of(`GET /v1/scopes/${t.org}/events`).some((call) => call.target.includes('kinds=rule.profile')),
      ).toBe(true),
    );
  });

  it('says that no rule has run, without the way to all runs, and no offer', async () => {
    const { t, row } = await world();
    hub(t, { offer: null, runs: [] });
    mount(t, row);
    await waitFor(() => expect(screen.getByTestId('task.automation.none')).toHaveTextContent('No rule has run'));
    expect(screen.queryByTestId('task.automation.offer')).toBeNull();
    expect(screen.queryByTestId('task.automation.runs.all')).toBeNull();
    // nothing shows a rule: no names are read
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)).toEqual([]);
  });

  it('starts the agent first and answers the offer as taken after that, then reads the section again', async () => {
    const { t, row } = await world();
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, (body) => {
      starts.order.push('answer');
      expect(body).toEqual({ answer: 'taken' });
      state.offer = offer({ state: 'taken', answered_by: t.me.id, answered_at: AT });
      return { offer: state.offer };
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    // the start form of the task page: the prompt preset with the title, editable, focused
    const prompt = screen.getByTestId('task.automation.offer.prompt');
    expect(prompt).toHaveValue('Fix the login');
    await waitFor(() => expect(prompt).toHaveFocus());
    fireEvent.change(prompt, { target: { value: 'Fix the login on Safari' } });
    const said = heard(screen.getByTestId('task.automation.offer.live'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    await waitFor(() =>
      expect(screen.getByTestId('task.automation.offer.text')).toHaveTextContent(
        /The offer of the rule "Offer an agent" was taken by .+\./,
      ),
    );
    expect(starts.calls).toEqual(['Fix the login on Safari']);
    expect(starts.order).toEqual(['start', 'answer']);
    expect(screen.queryByTestId('task.automation.offer.start')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
    expect(t.client.of(`GET /v1/tasks/${TASK}/offers`).length).toBeGreaterThanOrEqual(2);
    said.stop();
    expect(said.texts).toContain('The agent is started and the offer is answered as taken.');
    // the section keeps the focus, never the body
    await waitFor(() => expect(document.activeElement).not.toBe(document.body));
  });

  it.each([
    ['refused by the hub', new HubError('forbidden', 403), true],
    ['failed before its request went out', new HubError('unavailable', 503), false],
  ])('leaves the offer open when the start was %s, and answers nothing', async (_name, failure, posted) => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    starts.fail = failure;
    starts.posted = posted;
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    const refused = await screen.findByTestId('task.automation.offer.refused');
    expect(refused).toHaveTextContent(/The agent could not be started: .+\. The offer stays open\./);
    expect(t.client.of(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`)).toEqual([]);
    // the form stays, with the text typed, for another try
    expect(screen.getByTestId('task.automation.offer.prompt')).toHaveValue('Fix the login');
  });

  it('offers the answer again when it failed after the start, and never starts a second agent', async () => {
    const { t, row } = await world();
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    let fail = true;
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, () => {
      if (fail) throw new HubError('unavailable', 503);
      state.offer = offer({ state: 'taken', answered_by: t.me.id, answered_at: AT });
      return { offer: state.offer };
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    const refused = await screen.findByTestId('task.automation.offer.refused');
    expect(refused).toHaveTextContent(/The agent is started, but the offer could not be answered as taken/);
    expect(screen.queryByTestId('task.automation.offer.start')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('task.automation.offer.answer-retry'));
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'taken'));
    expect(starts.calls).toHaveLength(1);
    expect(t.client.of(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`)).toHaveLength(2);
  });

  it('dismisses without a start, and says a refusal in words and reads the section again', async () => {
    const { t, row } = await world();
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    const answer = held<void>();
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, async (body) => {
      expect(body).toEqual({ answer: 'dismissed' });
      await answer.promise;
      // meanwhile another writer answered it
      state.offer = offer({ state: 'taken', answered_by: SOMEONE, answered_at: AT });
      throw new HubError('conflict', 409);
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.dismiss'));
    expect(screen.getByTestId('task.automation.offer.pending')).toBeInTheDocument();
    await act(async () => answer.resolve());
    const refused = await screen.findByTestId('task.automation.offer.refused');
    expect(refused).toHaveAttribute('data-reason', 'answered');
    // what the offer now shows, read again after the refusal (finding 5 of the reviews of #2577)
    await waitFor(() =>
      expect(refused).toHaveTextContent(
        /The offer was answered or lapsed meanwhile\. It now reads: The offer of the rule "Offer an agent" was taken by .+\./,
      ),
    );
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'taken'));
    expect(starts.calls).toEqual([]);
  });

  it.each([
    ['forbidden', 403, 'This offer is not yours to answer'],
    ['not_found', 404, 'The offer is no longer there.'],
  ])('says the refusal %s of a dismissal in words', async (code, status, text) => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, () => {
      throw new HubError(code, status);
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.dismiss'));
    expect(await screen.findByTestId('task.automation.offer.refused')).toHaveTextContent(text);
  });

  it.each([
    ['cannot be read again', true],
    ['still reads as open', false],
  ])('says a refused dismissal in general words where the offer %s', async (_name, unreadable) => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, () => {
      if (unreadable) {
        t.client.on(`GET /v1/tasks/${TASK}/offers`, () => {
          throw new HubError('unavailable', 503);
        });
      }
      throw new HubError('conflict', 409);
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.dismiss'));
    const refused = await screen.findByTestId('task.automation.offer.refused');
    expect(refused).toHaveAttribute('data-reason', 'answered');
    expect(refused).toHaveTextContent('The offer was answered or lapsed meanwhile; the section shows it as it is now.');
    expect(refused).not.toHaveTextContent('It now reads');
  });

  it('opens the start form empty for a task whose title was not read, and starts nothing without a prompt', async () => {
    const { t, row } = await world();
    t.store.update('events', (events) => {
      const { [t.wg]: _gone, ...rest } = events;
      return rest;
    });
    hub(t, { offer: offer(), runs: [run(0)] });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    expect(screen.getByTestId('task.automation.offer.prompt')).toHaveValue('');
    expect(screen.getByTestId('task.automation.offer.submit')).toBeDisabled();
  });

  it('offers no answer to a reader the offer was not made to, nor to a reader who may not write', async () => {
    const { t, row } = await world();
    hub(t, { offer: offer({ offered_to: SOMEONE }), runs: [run(0)] });
    mount(t, row);
    await screen.findByTestId('task.automation.offer.to');
    expect(screen.getByTestId('task.automation.offer.to')).toHaveTextContent(/^Offered to: .+\.$/);
    expect(screen.queryByTestId('task.automation.offer.start')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.dismiss')).toBeNull();
    cleanup();
    hub(t, { offer: offer(), runs: [run(0)] });
    mount(t, row, false);
    await screen.findByTestId('task.automation.offer.to');
    expect(screen.queryByTestId('task.automation.offer.dismiss')).toBeNull();
  });

  it('offers only "Dismiss" where the hub offers no start of an agent, and says why', async () => {
    const { t, row } = await world({ actions: [] });
    hub(t, { offer: offer({ offered_to: t.me.id }), runs: [run(0)] });
    mount(t, row);
    await screen.findByTestId('task.automation.offer.dismiss');
    expect(screen.queryByTestId('task.automation.offer.start')).toBeNull();
    expect(screen.getByTestId('task.automation.offer.has-agent')).toHaveTextContent(
      'An agent cannot be started on this task now, so only "Dismiss" is offered.',
    );
  });

  it.each([
    ['dismissed', { state: 'dismissed', answered_at: AT }, 'was dismissed by'],
    ['lapsed', { state: 'lapsed', answered_at: AT }, 'lapsed: its person may no longer write this task.'],
  ])('shows an offer that was %s as one line without answers', async (_name, over, text) => {
    const { t, row } = await world();
    hub(t, { offer: offer({ answered_by: over.state === 'dismissed' ? t.me.id : null, ...over }), runs: [run(0)] });
    mount(t, row);
    await waitFor(() => expect(screen.getByTestId('task.automation.offer.text')).toHaveTextContent(text));
    expect(screen.queryByTestId('task.automation.offer.to')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.dismiss')).toBeNull();
  });

  it('says a failed read as a failure, never as nothing there, and reads again on request', async () => {
    const { t, row } = await world();
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}/offers`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { offers: [], next_before: null };
    });
    t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, () => ({ runs: [], next_before: null }));
    mount(t, row);
    const failed = await screen.findByTestId('task.automation.failed');
    expect(failed).toHaveTextContent(/The automation of this task could not be read: .+/);
    expect(screen.queryByTestId('task.automation.none')).toBeNull();
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.automation.retry'));
    await waitFor(() => expect(screen.getByTestId('task.automation.none')).toBeInTheDocument());
    expect(screen.queryByTestId('task.automation.failed')).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
  });

  it('says a failed read of the names once, the rules then without their names', async () => {
    const { t, row } = await world();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    hub(t, { offer: null, runs: [run(1), run(3)] });
    mount(t, row);
    const failed = await screen.findByTestId('task.automation.names-failed');
    expect(failed).toHaveTextContent(
      /The names of the rules could not be read: .+\. Rules are shown without their names\./,
    );
    expect(screen.getAllByTestId('task.automation.names-failed')).toHaveLength(1);
    expect(screen.getAllByTestId('task.automation.run.rule')[0]).toHaveTextContent('Rule "Rule without a name"');
  });

  it('shows nothing to a reader outside the organization, and reads nothing', async () => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    mount(t, row);
    await act(async () => undefined);
    expect(screen.queryByTestId('task.automation')).toBeNull();
    expect(t.client.of(`GET /v1/tasks/${TASK}/offers`)).toEqual([]);
    expect(t.client.of(`GET /v1/tasks/${TASK}/rule-runs`)).toEqual([]);
  });
});

// the findings of the reviews of #2577: the start form never sends a prompt twice, the section stays as the hub holds it
describe('the start of an agent from an offer, and the section kept fresh', () => {
  it('reads the offer and the task right before the start, and sends nothing when the offer was answered meanwhile', async () => {
    const { t, row } = await world();
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    const before = t.client.of(`GET /v1/tasks/${TASK}/offers`).length;
    // another person took the offer (and started an agent) while the form stood open
    state.offer = offer({ state: 'taken', answered_by: SOMEONE, answered_at: LATER });
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    const refused = await screen.findByTestId('task.automation.offer.refused');
    expect(refused).toHaveAttribute('data-reason', 'changed');
    expect(refused).toHaveTextContent(
      'The offer or the task changed meanwhile, so nothing was sent; the section shows it as it is now.',
    );
    expect(starts.calls).toEqual([]);
    expect(t.client.of(`GET /v1/tasks/${TASK}/offers`).length).toBeGreaterThan(before);
    expect(t.client.of(`GET /v1/tasks/${TASK}`).length).toBeGreaterThan(0);
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'taken'));
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
  });

  it('sends nothing when the hub no longer offers the start of an agent on the task', async () => {
    const { t, row, task } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    // an agent was started on the task meanwhile: the hub offers `start_agent` no more
    task.row = { ...task.row, actions: [], main_session_id: MAIN };
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    expect(await screen.findByTestId('task.automation.offer.refused')).toHaveAttribute('data-reason', 'changed');
    expect(starts.calls).toEqual([]);
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
  });

  it('checks again right before the prompt goes, after the device step, and sends nothing when an agent was started meanwhile', async () => {
    const { t, row, task } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    // the first check passes; another tab starts an agent while the device step runs, so the hub offers no start any more
    starts.device = () => {
      task.row = { ...task.row, actions: [], main_session_id: MAIN };
    };
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    expect(await screen.findByTestId('task.automation.offer.refused')).toHaveAttribute('data-reason', 'changed');
    expect(starts.calls).toHaveLength(1);
    expect(starts.sent).toEqual([]);
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
  });

  it('sends nothing when the check before the start cannot be read, and says so', async () => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    const refused = await screen.findByTestId('task.automation.offer.refused');
    expect(refused).toHaveTextContent(/Whether the offer is still open could not be read: .+\. Nothing was sent\./);
    expect(starts.calls).toEqual([]);
    // the form stays with the text typed for another try
    expect(screen.getByTestId('task.automation.offer.prompt')).toHaveValue('Fix the login');
  });

  it('closes the form once the section reads that the offer is no longer open', async () => {
    const { t, row } = await world();
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    expect(screen.getByTestId('task.automation.offer.form')).toBeInTheDocument();
    expect(explained('task.automation.offer.info')).toContain('the offer counts as taken');
    state.offer = offer({ state: 'dismissed', answered_by: SOMEONE, answered_at: LATER });
    // the reader's notification of the offer arrives (a live frame): the section reads again
    act(() => receive(t.store, frame(t, 'task.agent_offer', 1)));
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'dismissed'));
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.submit')).toBeNull();
  });

  it('never says that a start failed whose answer was lost: it reads again, and the offer is answered as taken from what the hub tells', async () => {
    const { t, row, task } = await world();
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, (body) => {
      expect(body).toEqual({ answer: 'taken' });
      state.offer = offer({ state: 'taken', answered_by: t.me.id, answered_at: LATER });
      return { offer: state.offer };
    });
    // the start reached the hub (the task has its main session now), but its answer was lost
    starts.fail = new HubError('unavailable', 0);
    starts.then = () => {
      task.row = { ...task.row, actions: [], main_session_id: MAIN };
      task.sessions = [mainSession(t, LATER)];
    };
    const view = mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    const doubt = await screen.findByTestId('task.automation.offer.refused');
    expect(doubt).toHaveAttribute('data-reason', 'doubt');
    expect(doubt).toHaveTextContent(
      'The answer to the start was lost, so the agent may have been started. Nothing is sent again; the section and the task are read again.',
    );
    expect(doubt).not.toHaveTextContent('could not be started');
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
    // the page shows the task as the hub read it again: an agent was started after the offer
    view.update(
      <AutomationSection
        row={{ ...row, actions: [], main_session_id: MAIN } as WorkRow}
        writer
        directory={EMPTY_DIRECTORY}
      />,
    );
    expect(await screen.findByTestId('task.automation.offer.started-after')).toHaveTextContent(
      'An agent was started on this task after the offer was made.',
    );
    expect(screen.queryByTestId('task.automation.offer.start')).toBeNull();
    fireEvent.click(screen.getByTestId('task.automation.offer.answer-taken'));
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'taken'));
    expect(starts.calls).toHaveLength(1);
  });

  it('keeps the doubt about a start whose answer was lost when the task cannot be read again either', async () => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    // the connection goes with the answer of the start: the read of the task after it fails as well
    starts.fail = new HubError('unavailable', 0);
    let before = 0;
    starts.then = () => {
      before = t.client.of(`GET /v1/tasks/${TASK}/offers`).length;
      t.client.on(`GET /v1/tasks/${TASK}`, () => {
        throw new HubError('unavailable', 0);
      });
    };
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    const doubt = await screen.findByTestId('task.automation.offer.refused');
    expect(doubt).toHaveAttribute('data-reason', 'doubt');
    // the section is read again all the same, and nothing is sent a second time
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/offers`).length).toBeGreaterThan(before));
    expect(screen.getByTestId('task.automation.offer.refused')).toHaveAttribute('data-reason', 'doubt');
    expect(starts.sent).toHaveLength(1);
  });

  it('offers the answer "taken" after a reload where an agent was started after the offer, and not for an earlier one', async () => {
    const { t, row } = await world({ actions: [], main_session_id: MAIN });
    const state = { offer: offer({ offered_to: t.me.id }) as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    putSession(t.store, mainSession(t, LATER).session as never, [], Date.now());
    mount(t, row);
    expect(await screen.findByTestId('task.automation.offer.started-after')).toBeInTheDocument();
    expect(screen.getByTestId('task.automation.offer.answer-taken')).toHaveTextContent('Answer as taken');
    expect(screen.getByTestId('task.automation.offer.dismiss')).toBeInTheDocument();
    cleanup();
    putSession(t.store, mainSession(t, EARLIER).session as never, [], Date.now());
    mount(t, row);
    await screen.findByTestId('task.automation.offer.dismiss');
    expect(screen.queryByTestId('task.automation.offer.started-after')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.answer-taken')).toBeNull();
    expect(screen.getByTestId('task.automation.offer.has-agent')).toBeInTheDocument();
  });

  it('says what the offer now shows when the answer "taken" meets an offer answered meanwhile', async () => {
    const { t, row } = await world();
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    let calls = 0;
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, () => {
      calls += 1;
      // the first answer reached the hub, but its answer was lost; the retry meets the offer answered
      state.offer = offer({ state: 'taken', answered_by: t.me.id, answered_at: LATER });
      if (calls === 1) throw new HubError('unavailable', 503);
      throw new HubError('conflict', 409);
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    fireEvent.click(await screen.findByTestId('task.automation.offer.answer-retry'));
    const refused = await screen.findByTestId('task.automation.offer.refused');
    await waitFor(() =>
      expect(refused).toHaveTextContent(/It now reads: The offer of the rule "Offer an agent" was taken by .+\./),
    );
    expect(starts.calls).toHaveLength(1);
  });

  it('closes the start form without a start, dismisses a refusal, and says the dismissal of the offer', async () => {
    const { t, row } = await world({ last_activity_at: null });
    const state = { offer: offer() as Record<string, unknown> | null, runs: [run(0)] };
    hub(t, state);
    let fail = true;
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, () => {
      if (fail) throw new HubError('unavailable', 503);
      // the hub names nobody: the line says "someone"
      state.offer = offer({ state: 'dismissed', answered_by: null, answered_at: LATER });
      return { offer: state.offer };
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.cancel'));
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('task.automation.offer.start')).toHaveFocus());
    expect(starts.calls).toEqual([]);
    const said = heard(screen.getByTestId('task.automation.offer.live'));
    fireEvent.click(screen.getByTestId('task.automation.offer.dismiss'));
    const refused = await screen.findByTestId('task.automation.offer.refused');
    expect(refused).toHaveTextContent(/The offer could not be answered: .+/);
    fireEvent.click(within(refused).getByTestId('task.automation.offer.refused.dismiss'));
    expect(screen.queryByTestId('task.automation.offer.refused')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('task.automation.offer.dismiss'));
    await waitFor(() =>
      expect(screen.getByTestId('task.automation.offer.text')).toHaveTextContent('was dismissed by someone.'),
    );
    said.stop();
    expect(said.texts).toContain('The offer is dismissed.');
  });

  it('sends one answer for a button pressed again while the answer is on its way, and opens no form meanwhile', async () => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    const answer = held<void>();
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, async () => {
      await answer.promise;
      return { offer: offer({ state: 'dismissed', answered_by: t.me.id, answered_at: LATER }) };
    });
    mount(t, row);
    const dismiss = await screen.findByTestId('task.automation.offer.dismiss');
    fireEvent.click(dismiss);
    fireEvent.click(dismiss);
    fireEvent.click(screen.getByTestId('task.automation.offer.start'));
    expect(screen.queryByTestId('task.automation.offer.form')).toBeNull();
    await act(async () => answer.resolve());
    expect(t.client.of(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`)).toHaveLength(1);
  });

  it('starts one agent for a form submitted again while the start runs', async () => {
    const { t, row, task } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    const read = held<unknown>();
    t.client.on(`GET /v1/tasks/${TASK}`, () => read.promise);
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, () => ({
      offer: offer({ state: 'taken', answered_by: t.me.id, answered_at: LATER }),
    }));
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    const form = screen.getByTestId('task.automation.offer.form');
    fireEvent.submit(form);
    fireEvent.submit(form);
    await act(async () => read.resolve({ task: task.row, sessions: [] }));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`)).toHaveLength(1));
    expect(starts.calls).toHaveLength(1);
  });

  it('answers "taken" once for a button pressed again while that answer is on its way', async () => {
    const { t, row } = await world({ actions: [], main_session_id: MAIN });
    hub(t, { offer: offer(), runs: [run(0)] });
    putSession(t.store, mainSession(t, LATER).session as never, [], Date.now());
    const answer = held<void>();
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, async () => {
      await answer.promise;
      return { offer: offer({ state: 'taken', answered_by: t.me.id, answered_at: LATER }) };
    });
    mount(t, row);
    const taken = await screen.findByTestId('task.automation.offer.answer-taken');
    fireEvent.click(taken);
    fireEvent.click(taken);
    await act(async () => answer.resolve());
    const sent = t.client.of(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`);
    expect(sent).toHaveLength(1);
    expect(sent[0]!.body).toMatchObject({ answer: 'taken' });
  });

  it('keeps what it shows of a task whose next read fails, and shows no answer of the task before', async () => {
    const { t, row } = await world();
    hub(t, { offer: null, runs: [run(0)] });
    const view = mount(t, row);
    await screen.findByTestId('task.automation.run');
    t.client.on(`GET /v1/tasks/${TASK}/offers`, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => receive(t.store, frame(t, 'automation.notice', 4)));
    await screen.findByTestId('task.automation.failed');
    expect(screen.getAllByTestId('task.automation.run')).toHaveLength(1);
    // a read of this task is on its way when the page turns to another task: its late answer is dropped
    const late = held<unknown>();
    t.client.on(`GET /v1/tasks/${TASK}/offers`, () => late.promise);
    act(() => receive(t.store, frame(t, 'automation.notice', 5)));
    const other = '0190f000-0000-7000-8000-00000000a002';
    t.client.on(`GET /v1/tasks/${other}/offers`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/tasks/${other}/rule-runs`, () => ({ runs: [], next_before: null }));
    view.update(<AutomationSection row={{ ...row, task_id: other } as WorkRow} writer directory={EMPTY_DIRECTORY} />);
    expect(screen.queryByTestId('task.automation.run')).toBeNull();
    await screen.findByTestId('task.automation.failed');
    await act(async () => late.resolve({ offers: [offer()], next_before: null }));
    expect(screen.getByTestId('task.automation.failed')).toBeInTheDocument();
    expect(screen.queryByTestId('task.automation.run')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer')).toBeNull();
  });

  it('reads again on a notification of the task, and not on one of another task', async () => {
    const { t, row } = await world();
    const state = { offer: null as Record<string, unknown> | null, runs: [] as unknown[] };
    hub(t, state);
    mount(t, row);
    await screen.findByTestId('task.automation.none');
    const reads = () => t.client.of(`GET /v1/tasks/${TASK}/offers`).length;
    const first = reads();
    act(() =>
      receive(t.store, { ...frame(t, 'task.agent_offer', 2), task_id: '0190f000-0000-7000-8000-0000000000aa' }),
    );
    await act(async () => undefined);
    expect(reads()).toBe(first);
    // a rule offered an agent and ran: neither touches the task's row, the reader's notification brings it
    state.offer = offer();
    state.runs = [run(0)];
    act(() => receive(t.store, frame(t, 'automation.notice', 3)));
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'open'));
    expect(screen.getAllByTestId('task.automation.run')).toHaveLength(1);
  });

  it('reads again when the reader comes back to the page', async () => {
    const { t, row } = await world();
    const state = { offer: null as Record<string, unknown> | null, runs: [] as unknown[] };
    hub(t, state);
    mount(t, row);
    await screen.findByTestId('task.automation.none');
    state.offer = offer({ offered_to: SOMEONE });
    act(() => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'open'));
  });

  it('offers no answer again after "taken" while the read of the section is still on its way', async () => {
    const { t, row } = await world();
    const reads: { resolve: (value: unknown) => void }[] = [];
    let hold = false;
    let released: unknown = null;
    t.client.on(`GET /v1/tasks/${TASK}/offers`, () => {
      if (released !== null) return released;
      if (!hold) return { offers: [offer()], next_before: null };
      const answer = held<unknown>();
      reads.push(answer);
      return answer.promise;
    });
    t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, () => ({ runs: [run(0)], next_before: null }));
    t.client.on(`POST /v1/tasks/${TASK}/offers/${OFFER}/answer`, () => {
      // the reads after the answer wait: the section still holds the offer open
      hold = true;
      return { offer: offer({ state: 'taken', answered_by: t.me.id, answered_at: AT }) };
    });
    mount(t, row);
    fireEvent.click(await screen.findByTestId('task.automation.offer.start'));
    fireEvent.click(screen.getByTestId('task.automation.offer.submit'));
    await waitFor(() => expect(reads.length).toBeGreaterThan(0));
    expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'open');
    expect(screen.queryByTestId('task.automation.offer.start')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.dismiss')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.answer-taken')).toBeNull();
    expect(screen.queryByTestId('task.automation.offer.answer-retry')).toBeNull();
    expect(starts.sent).toHaveLength(1);
    // the read arrives: the offer as the hub holds it, taken
    released = { offers: [offer({ state: 'taken', answered_by: t.me.id, answered_at: AT })], next_before: null };
    await act(async () => {
      for (const read of reads) read.resolve(released);
    });
    await waitFor(() => expect(screen.getByTestId('task.automation.offer')).toHaveAttribute('data-state', 'taken'));
  });

  it('runs at most one read at a time: live changes meanwhile ask for one more read after it', async () => {
    const { t, row } = await world();
    const answers: { resolve: (value: unknown) => void }[] = [];
    t.client.on(`GET /v1/tasks/${TASK}/offers`, () => {
      const answer = held<unknown>();
      answers.push(answer);
      return answer.promise;
    });
    t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, () => ({ runs: [], next_before: null }));
    const view = mount(t, row);
    await waitFor(() => expect(answers).toHaveLength(1));
    // three live changes of the task while the first read runs
    for (const n of [1, 2, 3]) {
      view.update(
        <AutomationSection
          row={{ ...row, last_activity_at: `2026-12-23T10:00:0${n}.000Z` } as WorkRow}
          writer
          directory={EMPTY_DIRECTORY}
        />,
      );
    }
    await act(async () => undefined);
    expect(answers).toHaveLength(1);
    await act(async () => answers[0]!.resolve({ offers: [], next_before: null }));
    // one more read for all three, and no other
    await waitFor(() => expect(answers).toHaveLength(2));
    await act(async () => answers[1]!.resolve({ offers: [], next_before: null }));
    await waitFor(() => expect(screen.getByTestId('task.automation.none')).toBeInTheDocument());
    expect(answers).toHaveLength(2);
  });
});

describe('the full list of the runs on a task', () => {
  function mountPage(t: WorkWorld, search = '') {
    const router = createMemoryRouter([{ path: '/o/:org/t/:task/rule-runs', element: <RuleRunsScreen /> }], {
      initialEntries: [`/o/${t.org}/t/${TASK}/rule-runs${search}`],
    });
    render(
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
  }

  it('reads the pages by the cursor, names each rule, and says a failed further page above the list', async () => {
    const { t } = await world();
    let failSecond = true;
    t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, (_body, target) => {
      if (!target.includes('before='))
        return { runs: Array.from({ length: 200 }, (_, n) => run(n)), next_before: runId(199) };
      if (failSecond) throw new HubError('unavailable', 503);
      return { runs: [run(200)], next_before: null };
    });
    mountPage(t);
    await waitFor(() =>
      expect(screen.getByTestId('task.rule-runs.page.title')).toHaveTextContent('Runs of rules on #9 Fix the login'),
    );
    const first = await screen.findAllByTestId('task.rule-runs.item');
    expect(within(first[0]!).getByTestId('task.automation.run.rule')).toHaveTextContent('Rule "Offer an agent"');
    toEnd('task.rule-runs.page.rows');
    readOn('task.rule-runs.page.rows');
    const failed = await screen.findByTestId('task.rule-runs.page.more-failed');
    expect(failed).toHaveTextContent('The runs could not be read');
    expect(screen.getAllByTestId('task.rule-runs.item').length).toBeGreaterThan(0);
    failSecond = false;
    fireEvent.click(within(failed).getByTestId('task.rule-runs.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.rule-runs.page.more-failed')).toBeNull());
    const asked = t.client.of(`GET /v1/tasks/${TASK}/rule-runs`).map((call) => call.target.split('?')[1]);
    // every page names the order, so the first one tells whether the hub orders the list
    const next = `limit=200&sort=newest&before=${runId(199)}`;
    expect(asked).toEqual(['limit=200&sort=newest', next, next]);
  });

  it('goes on behind the first page with the oldest first by the cursor the hub names, unchanged', async () => {
    const { t } = await world();
    // as the hub answers it behind the run 199: an opaque text, no ID of a run
    const cursor =
      'eyJhdCI6MCwiaWQiOiJiZGZhZTE4YTQ1ZTFhYmM0fDAxOTBmMDAwLTAwMDAtNzAwMC04MDAwLTAwMDAwMDBiMDE5OSJ9';
    t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, (_body, target) =>
      target.includes('before=')
        ? { runs: [run(200)], next_before: null }
        : { runs: Array.from({ length: 200 }, (_, n) => run(n)), next_before: cursor },
    );
    mountPage(t, '?sort=oldest');
    const first = await screen.findAllByTestId('task.rule-runs.item');
    expect(first[0]!.dataset.run).toBe(runId(0));
    toEnd('task.rule-runs.page.rows');
    readOn('task.rule-runs.page.rows');
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/rule-runs`)).toHaveLength(2));
    toEnd('task.rule-runs.page.rows');
    await waitFor(() =>
      expect(screen.getAllByTestId('task.rule-runs.item').map((row) => row.dataset.run)).toContain(runId(200)),
    );
    expect(screen.queryByTestId('task.rule-runs.page.failed')).toBeNull();
    const asked = t.client.of(`GET /v1/tasks/${TASK}/rule-runs`).map((call) => call.target.split('?')[1]);
    expect(asked).toEqual(['limit=200&sort=oldest', `limit=200&sort=oldest&before=${cursor}`]);
  });

  it('orders the whole list by the name of the rule, whose further page it reads for that', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, (_body, target) =>
      target.includes('before=')
        ? { runs: [run(2)], next_before: null }
        : { runs: [run(1), run(0)], next_before: runId(0) },
    );
    mountPage(t);
    const shown = () => screen.getAllByTestId('task.rule-runs.item').map((row) => row.dataset.run);
    await waitFor(() => expect(shown().slice(0, 2)).toEqual([runId(1), runId(0)]));
    const sort = screen.getByTestId('task.rule-runs.page.sort');
    // the hub makes both orders of time, the browser the one by name
    expect([...sort.querySelectorAll('option')].map((option) => option.value)).toEqual(['newest', 'oldest', 'name']);
    fireEvent.change(sort, { target: { value: 'name' } });
    // the rule without a readable name comes last
    await waitFor(() => expect(shown()).toEqual([runId(0), runId(2), runId(1)]));
  });

  it('says above the list that the names of the rules could not be read, the runs then without them', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    hub(t, { offer: null, runs: [run(1)] });
    mountPage(t);
    expect(await screen.findByTestId('task.rule-runs.page.names-failed')).toHaveTextContent(
      /The names of the rules could not be read: .+\. Rules are shown without their names\./,
    );
    expect(screen.getByTestId('task.automation.run.rule')).toHaveTextContent('Rule "Rule without a name"');
    expect(screen.queryByTestId('task.rule-runs.page.more-failed')).toBeNull();
  });

  it('names no rule to a reader outside the organization, and reads no names', async () => {
    const { t } = await world();
    hub(t, { offer: null, runs: [run(0)] });
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    mountPage(t);
    expect(await screen.findByTestId('task.automation.run.rule')).toHaveTextContent('Rule "Rule without a name"');
    const names = t.client.of(`GET /v1/scopes/${t.org}/events`).filter((call) => call.target.includes('rule.profile'));
    expect(names).toEqual([]);
  });

  it('says a failed first read instead of the list, and reads again on request', async () => {
    const { t } = await world();
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}/rule-runs`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { runs: [], next_before: null };
    });
    mountPage(t);
    const failed = await screen.findByTestId('task.rule-runs.page.failed');
    expect(screen.queryByTestId('task.rule-runs.page.empty')).toBeNull();
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.rule-runs.page.failed.retry'));
    await waitFor(() => expect(screen.getByTestId('task.rule-runs.page.empty')).toHaveTextContent('No rule has run'));
  });
});
