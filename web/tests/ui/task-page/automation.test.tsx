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
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import type { WorkRow } from '../../../src/core/work/naming';
import { I18nProvider } from '../../../src/ui/i18n';
import { AutomationSection } from '../../../src/ui/screens/task/work/AutomationField';
import { RuleRunsScreen } from '../../../src/ui/screens/task/work/RuleRunsScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { putSealed, sealed } from '../../core/work/fixtures';
import { mountWork, workWorld, type WorkWorld } from '../work/world';
import { heard, held, named, stored, TASK } from './kit';

// the start of an agent (`startAgent` of the task page's "Start agent"): recorded and answered by the test
const starts = vi.hoisted(() => ({ calls: [] as string[], fail: null as unknown, order: [] as string[] }));
vi.mock('../../../src/core/tasks/tickets', async (original) => {
  const module = await original<typeof import('../../../src/core/tasks/tickets')>();
  return {
    ...module,
    startAgent: async (_context: unknown, _row: unknown, text: string) => {
      starts.calls.push(text);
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
  starts.fail = null;
  starts.order = [];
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
  return { t, row };
}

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

  it('leaves the offer open when the agent could not be started, and answers nothing', async () => {
    const { t, row } = await world();
    hub(t, { offer: offer(), runs: [run(0)] });
    starts.fail = new HubError('unavailable', 503);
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
    expect(refused).toHaveTextContent('The offer was answered or lapsed meanwhile; the section shows it as it is now.');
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

describe('the full list of the runs on a task', () => {
  function mountPage(t: WorkWorld) {
    const router = createMemoryRouter([{ path: '/o/:org/t/:task/rule-runs', element: <RuleRunsScreen /> }], {
      initialEntries: [`/o/${t.org}/t/${TASK}/rule-runs`],
    });
    render(
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
  }

  /** Moves the list's window to its end, where "Load more" stands. */
  function toEnd() {
    for (let step = 0; step < 30 && screen.queryByTestId(/load-more$/) === null; step += 1) {
      const older = screen.queryByTestId(/\.older$/);
      if (older === null) return;
      fireEvent.click(older);
    }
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
    toEnd();
    fireEvent.click(screen.getByTestId(/load-more$/));
    const failed = await screen.findByTestId('task.rule-runs.page.more-failed');
    expect(failed).toHaveTextContent('The runs could not be read');
    expect(screen.getAllByTestId('task.rule-runs.item').length).toBeGreaterThan(0);
    failSecond = false;
    fireEvent.click(within(failed).getByTestId('task.rule-runs.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.rule-runs.page.more-failed')).toBeNull());
    const asked = t.client.of(`GET /v1/tasks/${TASK}/rule-runs`).map((call) => call.target.split('?')[1]);
    expect(asked).toEqual(['limit=200', `limit=200&before=${runId(199)}`, `limit=200&before=${runId(199)}`]);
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
