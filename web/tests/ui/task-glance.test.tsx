// The task at a glance on the task page (`GET /v1/tasks/{task}/glance`, contracts/changes/TASK-GLANCE.md;
// `ui/screens/task/glance/`) in jsdom against the core task world and the shared contract fixtures
// (`contracts/fixtures/api/task-glance.response/valid/*.json`) with variants of them, each part in its place of the DFX
// Work design: the page as before without a glance (404, a failed first read), the head with its pull requests in the
// sub-line, the last step and the figures on the tab "Details", the waiting question and approval with their controls
// below the head, no pull request, one open pull request, several, merged on develop only, on staging, on main,
// reverted, an unknown stage with its reason, more than ten as cards on the tab "Pull requests", the live reload on the
// task's frames, a failed re-read, every piece of information once, and German.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { openEvent } from '../../src/core/crypto/event';
import { epochKey, WG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putOperations } from '../../src/core/store/slices/operations';
import { frames } from '../../src/core/store/slices/repos';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { glanceOf } from '../../src/core/tasks/glance';
import { GlancePullsScreen } from '../../src/ui/screens/task/glance/GlancePullsScreen';
import { GLANCE_PULLS_MS, GLANCE_SETTLE_MS } from '../../src/ui/screens/task/glance/useGlance';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { consumptionBody } from '../core/consumption/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { mount, TASK, verified } from './chat-world';
import { explained } from './explained';
import { names } from './org-world';

const PAGE = '/o/:org/t/:task';
const OP = '0190f000-0000-7000-8000-0000000000b1';
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';

type Json = Record<string, unknown>;

/** The `glance` of a shared contract fixture. */
const fixture = (name: string): Json =>
  (
    JSON.parse(
      readFileSync(
        join(import.meta.dirname, '../../../contracts/fixtures/api/task-glance.response/valid', `${name}.json`),
        'utf8',
      ),
    ) as { glance: Json }
  ).glance;

const PULLS = fixture('pulls').pulls as Json[];
/** The draft pull request of the fixture (one open pull request: Review 1 done, CI running, a conflict). */
const DRAFT = PULLS[0]!;
/** The merged one: develop and staging reached, main outstanding with the open release #13. */
const MERGED = PULLS[1]!;

const stage = (branch: string, state: string, extra: Json = {}): Json => ({
  branch,
  state,
  via: state === 'reached' ? 'ancestor' : null,
  at: state === 'reached' ? '2026-11-21T12:25:00.000Z' : null,
  reason: null,
  release_pull: null,
  checked_at: '2026-11-21T12:26:00.000Z',
  ...extra,
});

const DEVELOP = stage('develop', 'reached', { via: 'merge', checked_at: null });

/** A merged pull request with `stages`. */
const merged = (number: number, stages: Json[], extra: Json = {}): Json => ({
  ...MERGED,
  number,
  url: `https://github.com/dfxswiss/agent/pull/${number}`,
  title: `01930003 - Merged change ${number}`,
  stages,
  ...extra,
});

/** The attention record of a task that waits for its owner's answer (or approval). */
const asking = (t: TaskWorld, reason: 'question' | 'approval', action: 'answer' | 'approve'): Json => ({
  ...(fixture('no-pull').attention as Json),
  task_id: TASK,
  reason,
  agent_state: reason,
  ref_id: OP,
  next_action: action,
  situation: action,
  waits_for: t.me.id,
});

interface Options {
  /** The glance (its `task` is the page's row); a function that throws refuses; `null`: no route (404). */
  readonly glance?: ((t: TaskWorld, row: TaskRow) => Json) | null;
  readonly task?: Readonly<Record<string, unknown>>;
  readonly locale?: 'en' | 'de';
  readonly search?: string;
  /** No names of people and workgroups are known. */
  readonly unnamed?: boolean;
  /** The whole answer of the glance route (instead of `{ glance }`). */
  readonly route?: (t: TaskWorld, row: TaskRow) => unknown;
  /** Runs before the page is mounted. */
  readonly before?: (t: TaskWorld) => void;
  /** The full list of the pull requests (`/o/:org/t/:task/pulls`) instead of the task page. */
  readonly all?: boolean;
  /** Act as a plain member (not admin) of the organization. */
  readonly member?: boolean;
  /** A private organization (the default) or a shared one. */
  readonly private?: boolean;
  /** The pull requests the task's tab "Pull requests" lists (its links, sealed as a device seals them). */
  readonly linked?: readonly {
    readonly repo: string;
    readonly number: number;
    readonly outcome?: 'merged' | 'closed';
    /** The merge state the platform keeps for the link (`pr_watch`). */
    readonly watch?: 'conflict' | 'clean';
  }[];
}

/** The glance of `row`: the no-pull fixture without its question, with `overrides`. */
const base = (_t: TaskWorld, row: TaskRow, overrides: Json = {}): Json => ({
  ...fixture('no-pull'),
  task: row,
  attention: null,
  state: 'working',
  waiting: null,
  last_step: {
    operation_id: OP,
    type: 'github.push',
    state: 'succeeded',
    at: '2026-11-21T12:04:00.000Z',
  },
  ...overrides,
});

async function glancePage(options: Options = {}) {
  const t = await taskWorld({ member: options.member ?? false, private: options.private ?? true });
  const row = taskRow(t, {
    number: 42,
    state: 'working',
    title_event_id: 'id-1',
    created_at: '2026-11-20T09:15:00.000Z',
    last_activity_at: '2026-11-21T10:30:00.000Z',
    state_at: '2026-11-21T08:00:00.000Z',
    runtime_ms: 4_980_000,
    ...options.task,
  }) as TaskRow;
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [], transitions: [] }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
  t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 1_234_567, next_before: null }));
  t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => consumptionBody(TASK));
  const links = await Promise.all(
    (options.linked ?? []).map(async ({ outcome, watch, ...ref }) => ({
      ...(await sealedRow(t, { task: TASK, ref, ...(outcome !== undefined && { outcome }) })),
      ...(watch !== undefined && { watch: { state: watch, checked_at: '2026-11-21T12:30:00.000Z', current: true } }),
    })),
  );
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: links, next_cursor: null }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
  // the operation the task waits on, with its sealed question opened (`Actions`)
  t.client.on(`GET /v1/operations/${OP}`, () => {
    throw new HubError('unavailable', 503);
  });
  if (!options.unnamed) names(t as never, { [t.me.id]: 'Ada Lovelace' }, { [t.wg]: 'Research' });
  putEvents(t.store, t.wg, [verified(t, 'task.meta', { title: 'Review the invoices' }, { seq: 1 })]);
  const glance = options.glance === undefined ? (w: TaskWorld, r: TaskRow) => base(w, r) : options.glance;
  if (options.route !== undefined) t.client.on(`GET /v1/tasks/${TASK}/glance`, () => options.route!(t, row));
  else if (glance !== null) t.client.on(`GET /v1/tasks/${TASK}/glance`, () => ({ glance: glance(t, row) }));
  options.before?.(t);
  const mounted = mount(
    t,
    [
      { path: PAGE, element: <TaskScreen /> },
      { path: `${PAGE}/pulls`, element: <GlancePullsScreen /> },
    ],
    `/o/${t.org}/t/${TASK}${options.all ? '/pulls' : ''}${options.search ?? ''}`,
    options.locale,
  );
  if (!options.all) await screen.findByTestId('task.screen');
  return { t, row, ...mounted };
}

/** Waits for the glance on the page. */
const shown = () => waitFor(() => expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'ready'));
/** Waits for the cards of the full list of the pull requests. */
const cards = () => waitFor(() => expect(screen.getAllByTestId('glance.pull').length).toBeGreaterThan(0));
/** The last step's state word on the tab "Details" (the card "Activity"). */
const stepState = () => screen.getByTestId('glance.step.state');
const glanceReads = (t: TaskWorld) => t.client.of(`GET /v1/tasks/${TASK}/glance`).length;

/** The question of the operation `OP`, sealed by its device, and the hub's row of the operation. */
function askedOperation(t: TaskWorld, type: 'human.question' | 'human.approval', question: string) {
  putEvents(t.store, t.wg, [
    {
      org: t.org,
      scopeId: t.wg,
      scopeSeq: 2,
      receivedAt: null,
      event: { header: {} },
      status: 'verified',
      code: null,
      header: {
        id: 'e2',
        ts: '2026-11-21T12:05:00.000Z',
        kind: 'operation.params',
        ref: OP,
        author: DEVICE,
        task: TASK,
      },
      body: { operation_id: OP, type, params: { question } },
    },
  ]);
  putOperations(t.store, [
    {
      operation_id: OP,
      org_id: t.org,
      wg_id: t.wg,
      task_id: TASK,
      session_id: 's1',
      device_id: DEVICE,
      actor_id: DEVICE,
      type,
      state: 'executing',
      error_code: null,
      retryable: false,
      duplicate_of: null,
      attempt: 1,
      params_event_id: null,
      result_event_id: null,
      created_at: '2026-11-21T12:05:00.000Z',
      decided_at: null,
      started_at: null,
      finished_at: null,
    },
  ]);
}

/** The texts of the prompts sent to the task (opened with the workgroup key). */
async function sent(t: TaskWorld): Promise<string[]> {
  const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
  const sig = b64uDecode(t.me.identity.public().sig);
  return Promise.all(
    t.client.of(`POST /v1/tasks/${TASK}/prompts`).map(async (call) => {
      const event = (call.body as { event: never }).event;
      return (JSON.parse(fromUtf8(await openEvent(key, event, sig))) as { text: string }).text;
    }),
  );
}

describe('the contract', () => {
  it('reads both fixtures, with the usage totals in the store form', () => {
    for (const name of ['pulls', 'no-pull']) expect(glanceOf(fixture(name))).not.toBeNull();
    expect(glanceOf(fixture('no-pull'))!.usage).toMatchObject({ valueMicroUsd: 1500, inputTokens: 1200 });
    expect(glanceOf({ ...fixture('no-pull'), usage: { value_micro_usd: -1 } })).toBeNull();
  });

  it('tells a task that goes on by itself from one that waits for a person, also after an older hub', () => {
    const wait = { cause: 'test_vm', since: '2026-11-21T12:05:00.000Z' };
    expect(glanceOf(fixture('pending'))).toMatchObject({ state: 'waiting', state_word: 'pending', wait });
    const { state_word: _word, wait: _wait, ...older } = fixture('pending');
    expect(glanceOf(older)).toMatchObject({ state: 'waiting', state_word: 'waiting', wait: null });
    expect(glanceOf({ ...older, state_word: 'later' })).toBeNull();
    expect(glanceOf({ ...older, wait: { cause: 'test_vm' } })).toBeNull();
  });
});

describe('without a glance', () => {
  it('keeps the head of before when the hub has no glance (404)', async () => {
    const { t } = await glancePage({ glance: null });
    await waitFor(() => expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'off'));
    expect(screen.queryByTestId('task.details.step')).toBeNull();
    expect(screen.getByTestId('task.title')).toHaveTextContent('Review the invoices');
    expect(screen.getByTestId('task.runtime')).toBeInTheDocument();
    // the hub without the glance is not asked again on the task's frames
    act(() =>
      putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, last_activity_at: '2026-11-21T11:00:00.000Z' }]),
    );
    await new Promise((resolve) => setTimeout(resolve, GLANCE_SETTLE_MS * 2));
    expect(glanceReads(t)).toBe(1);
  });

  it('keeps the head of before when the first read fails', async () => {
    await glancePage({
      glance: () => {
        throw new HubError('unavailable', 503);
      },
    });
    await waitFor(() => expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'off'));
    expect(screen.queryByTestId('task.details.step')).toBeNull();
    expect(screen.getByTestId('task.state')).toBeInTheDocument();
  });
});

describe('what the task is and what it does', () => {
  it('keeps the head of the design and puts the last step and the figures on the tab "Details"', async () => {
    const { t } = await glancePage({
      glance: (w, row) =>
        base(w, row, {
          model_id: 'claude-opus-5-5',
          subagents: { active: 1, total: 3 },
          pulls: [DRAFT],
          pulls_total: 1,
          usage: { ...(fixture('no-pull').usage as Json), value_micro_usd: 2_500_000 },
        }),
    });
    await shown();
    // the head: the title, the sub-line with the number, the workgroup and the glance's pull requests - nothing else
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Review the invoices');
    const subline = screen.getByTestId('task.subline');
    expect(subline).toHaveTextContent('#42·Research·#12');
    expect(within(subline).getByTestId('task.subline.pull')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=pulls`);
    // a short number is a 44 px target on a phone, as wide as it is high
    expect(within(subline).getByTestId('task.subline.pull').className).toContain('max-md:min-w-11');
    for (const id of ['glance.where', 'glance.owner', 'glance.state', 'glance.facts', 'glance.pulls'])
      expect(screen.queryByTestId(id)).toBeNull();
    // the card "Activity": the last step as a link to its operation, the runtime and what the task really cost
    const summary = screen.getByTestId('task.details.summary');
    const step = within(summary).getByTestId('glance.step.link');
    expect(step).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=operations&op=${OP}`);
    expect(stepState()).toHaveTextContent('Done');
    expect(within(summary).getByTestId('task.runtime')).toHaveTextContent('1 h 23 min');
    expect(await within(summary).findByTestId('task.details.charges.link')).toHaveTextContent('$1.23');
    // the card "Agent": the subagents at work beside the main session
    const agent = screen.getByTestId('task.details.agent-card');
    expect(within(agent).getByTestId('glance.subagents')).toHaveTextContent('Subagents at work 1 of 3');
    // nothing waits: no card
    expect(screen.queryByTestId('glance.waiting')).toBeNull();
  });

  it('says that no step was made yet and shows no subagents while there are none', async () => {
    await glancePage({
      glance: (w, row) => base(w, row, { last_step: null, model_id: null, subagents: { active: 0, total: 0 } }),
    });
    await shown();
    expect(screen.getByTestId('glance.step.none')).toHaveTextContent('No step yet');
    expect(screen.queryByTestId('glance.subagents')).toBeNull();
  });
});

describe('what the task waits for', () => {
  it('puts the question first, with the answer field, and sends the answer', async () => {
    const { t } = await glancePage({
      glance: (w, row) => ({ ...fixture('no-pull'), task: row, attention: asking(w, 'question', 'answer') }),
    });
    askedOperation(t, 'human.question', 'Which branch?');
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ scope_seq: 9, session_id: 's9' }));
    await shown();
    const card = await screen.findByTestId('glance.waiting');
    // the most prominent part: right below the head, before the tabs
    const order = [...screen.getByTestId('task.screen').querySelectorAll('[data-testid]')].map(
      (node) => (node as HTMLElement).dataset.testid,
    );
    expect(order.indexOf('task.title')).toBeLessThan(order.indexOf('glance.waiting'));
    expect(order.indexOf('glance.waiting')).toBeLessThan(order.indexOf('task.tabs'));
    expect(card).toHaveAttribute('data-action', 'answer');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('The agent asks a question');
    expect(within(card).getByTestId('glance.waiting.person')).toHaveTextContent('It waits for you');
    expect(await within(card).findByTestId('attention.question')).toHaveTextContent('Which branch?');
    fireEvent.change(within(card).getByTestId('attention.answer'), { target: { value: 'main' } });
    fireEvent.click(within(card).getByTestId('attention.answer.send'));
    expect(await within(card).findByTestId('attention.sent')).toBeInTheDocument();
    expect(await sent(t)).toEqual(['main']);
  });

  it('approves right in the card with exactly "Approved."', async () => {
    const { t } = await glancePage({
      glance: (w, row) => ({
        ...fixture('no-pull'),
        task: row,
        attention: asking(w, 'approval', 'approve'),
        waiting: { ...(fixture('no-pull').waiting as Json), reason: 'approval', action: 'approve' },
      }),
    });
    askedOperation(t, 'human.approval', 'May I delete the branch?');
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ scope_seq: 9, session_id: 's9' }));
    await shown();
    const card = screen.getByTestId('glance.waiting');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('The agent asks for an approval');
    expect(await within(card).findByTestId('attention.question')).toHaveTextContent('May I delete the branch?');
    fireEvent.click(within(card).getByTestId('attention.approve'));
    expect(await within(card).findByTestId('attention.sent')).toBeInTheDocument();
    expect(await sent(t)).toEqual(['Approved.']);
  });

  it('names another person it waits for', async () => {
    await glancePage({
      glance: (w, row) => ({
        ...fixture('no-pull'),
        task: row,
        attention: { ...asking(w, 'question', 'answer'), waits_for: '0190f000-0000-7000-8000-0000000000e9' },
      }),
    });
    await shown();
    const person = screen.getByTestId('glance.waiting.person');
    expect(person.textContent).toMatch(/^It waits for /);
    expect(person.textContent).not.toContain('you');
  });
});

describe('the pull requests (the cards of their full list)', () => {
  it('keeps the tab one table with every state word and leads to the cards from it', async () => {
    const { t } = await glancePage({
      search: '?tab=pulls',
      glance: (w, row) => base(w, row, { pulls: [{ ...MERGED, number: 30 }], pulls_total: 1 }),
      linked: [{ repo: 'DFXswiss/agent', number: 30, outcome: 'merged' }],
    });
    await shown();
    // the prototype's single table: no card on the tab, the row keeps its state word
    expect(screen.queryByTestId('glance.pull')).toBeNull();
    const row = await screen.findByTestId('pulls.item');
    expect(row).toHaveAttribute('data-glance', 'no');
    expect(within(row).getByTestId('pulls.state')).toHaveAttribute('data-state', 'merged');
    const stages = screen.getByTestId('task.pulls.stages');
    expect(stages).toHaveTextContent('Where each change is');
    // the table reads on while it is scrolled: the link and the field for an address stand above it
    for (const above of [stages, screen.getByTestId('pulls.link.input')])
      expect(above.compareDocumentPosition(row)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(stages).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/pulls`);
  });

  it('offers no way to the cards while the task has no pull request', async () => {
    await glancePage({ search: '?tab=pulls' });
    await shown();
    expect(screen.queryByTestId('task.pulls.stages')).toBeNull();
  });

  it('shows one open pull request with its state, author, reviews, CI and merge state', async () => {
    await glancePage({ all: true, glance: (w, row) => base(w, row, { pulls: [DRAFT], pulls_total: 1 }) });
    await cards();
    const pull = screen.getByTestId('glance.pull');
    expect(pull).toHaveAccessibleName('01930003 - Draft of the change');
    // the identity as the row of the tab "Pull requests" renders it (`PullName` of `ui/pulls/PullRow.tsx`)
    const link = within(pull).getByTestId('glance.pull.github');
    expect(within(link).getByTestId('glance.pull.name')).toHaveTextContent('dfxswiss/agent#12');
    expect(link).toHaveAccessibleName('dfxswiss/agent#12 on GitHub');
    expect(link).toHaveAttribute('href', 'https://github.com/dfxswiss/agent/pull/12');
    expect(link).toHaveAttribute('target', '_blank');
    expect(within(pull).getByTestId('glance.pull.title')).toHaveTextContent('01930003 - Draft of the change');
    expect(within(pull).getByTestId('glance.pull.review1')).toHaveTextContent('Review 1 passed');
    expect(within(pull).getByTestId('glance.pull.review1')).toHaveAttribute('data-tone', 'good');
    expect(within(pull).getByTestId('glance.pull.review2')).toHaveTextContent('Review 2 not yet');
    expect(within(pull).getByTestId('glance.pull.ci')).toHaveTextContent('CI running');
    expect(within(pull).getByTestId('glance.pull.branches')).toHaveTextContent('feature/change → develop');
    expect(within(pull).getByTestId('glance.pull.state')).toHaveTextContent('Draft');
    expect(within(pull).getByTestId('glance.pull.mergeable')).toHaveTextContent('Conflict');
    expect(within(pull).getByTestId('glance.pull.mergeable')).toHaveAttribute('data-tone', 'bad');
    expect(within(pull).getByTestId('glance.pull.author')).toHaveTextContent(/^by /);
    // an open pull request has no stages
    expect(within(pull).queryByTestId('glance.stages')).toBeNull();
    expect(within(pull).queryByTestId('glance.pull.ready')).toBeNull();
  });

  it('leaves the rows of the tab as they are without a glance', async () => {
    await glancePage({
      search: '?tab=pulls',
      glance: null,
      linked: [{ repo: 'dfxswiss/agent', number: 30, outcome: 'merged' }],
    });
    await waitFor(() => expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'off'));
    const row = await screen.findByTestId('pulls.item');
    expect(row).toHaveAttribute('data-glance', 'no');
    expect(within(row).getByTestId('pulls.state')).toHaveAttribute('data-state', 'merged');
  });

  it.each([
    ['clean', 'No conflict'],
    ['unknown', 'Merge state not known'],
  ])('says the merge state %s of an open pull request', async (mergeable, text) => {
    await glancePage({
      all: true,
      glance: (w, row) => base(w, row, { pulls: [{ ...DRAFT, state: 'open', mergeable }], pulls_total: 1 }),
    });
    await cards();
    expect(screen.getByTestId('glance.pull.state')).toHaveTextContent('Open');
    expect(screen.getByTestId('glance.pull.mergeable')).toHaveTextContent(text);
  });

  it('tells every review state and a pull request ready to merge', async () => {
    const review = (fields: Json) => ({
      count: 1,
      result: null,
      head_sha: null,
      on_head: true,
      done: false,
      ...fields,
    });
    const open = (number: number, review1: Json, review2: Json, extra: Json = {}): Json => ({
      ...DRAFT,
      number,
      state: 'open',
      review1,
      review2,
      ...extra,
    });
    await glancePage({
      all: true,
      glance: (w, row) =>
        base(w, row, {
          pulls: [
            open(1, review({ result: 'defects' }), review({ result: 'invalid' }), {
              ci: 'failure',
              mergeable: 'unknown',
            }),
            open(2, review({ on_head: false, result: 'no_defect' }), review({}), {
              ci: 'success',
              mergeable: 'clean',
              merge_ready: true,
            }),
          ],
          pulls_total: 2,
        }),
    });
    await cards();
    // the full list orders the cards newest first: each by its number
    const byNumber = (number: number) =>
      screen.getAllByTestId('glance.pull').find((node) => node.dataset.number === String(number));
    const [first, second] = [byNumber(1), byNumber(2)];
    expect(within(first!).getByTestId('glance.pull.review1')).toHaveTextContent('Review 1 found defects');
    expect(within(first!).getByTestId('glance.pull.review2')).toHaveTextContent('Review 2 invalid');
    expect(within(first!).getByTestId('glance.pull.ci')).toHaveTextContent('CI failed');
    expect(within(first!).queryByTestId('glance.pull.ready')).toBeNull();
    expect(within(second!).getByTestId('glance.pull.review1')).toHaveTextContent('Review 1 on an older head');
    expect(within(second!).getByTestId('glance.pull.review2')).toHaveTextContent('Review 2 without a result');
    expect(within(second!).getByTestId('glance.pull.ci')).toHaveTextContent('CI passed');
    expect(within(second!).getByTestId('glance.pull.ready')).toHaveTextContent('Ready to merge');
  });

  it.each([
    ['en', 'Not ready to merge – Merge blockers: Open merge blockers: 2'],
    ['de', 'Nicht bereit zum Mergen – Merge-Blocker: Offene Merge-Blocker: 2'],
  ] as const)(
    'names the condition that holds a pull request instead of "ready to merge", in %s',
    async (locale, line) => {
      const clean = { state: 'open', ci: 'success', mergeable: 'clean', merge_ready: false };
      const hold = { kind: 'review1_blockers', found: { code: 'blockers', values: { count: 2 } } };
      await glancePage({
        all: true,
        locale,
        glance: (w, row) => base(w, row, { pulls: [{ ...DRAFT, ...clean, merge_hold: hold }], pulls_total: 1 }),
      });
      await cards();
      expect(screen.getByTestId('glance.pull.hold')).toHaveTextContent(line);
      expect(screen.queryByTestId('glance.pull.ready')).toBeNull();
    },
  );

  it('refuses a glance whose condition is out of form', () => {
    const answer = (hold: unknown) => {
      const glance = fixture('pulls');
      const [first, ...rest] = glance.pulls as Json[];
      return { ...glance, pulls: [{ ...first, merge_hold: hold }, ...rest] };
    };
    expect(glanceOf(answer(null))).not.toBeNull();
    expect(glanceOf(answer({ kind: 'all_checks' }))).toBeNull();
  });

  it('keeps the condition as its reader gives it: a count as the text the sentence takes', () => {
    const glance = fixture('pulls');
    const [first, second] = glance.pulls as Json[];
    const { merge_hold: _before, ...older } = second as Json; // a hub from before the field
    const hold = { kind: 'review1_blockers', found: { code: 'blockers', values: { count: 2 } } };
    const found = glanceOf({ ...glance, pulls: [{ ...first, merge_hold: hold }, older] });
    expect(found!.pulls.map((pull) => pull.merge_hold)).toStrictEqual([
      { kind: 'review1_blockers', found: { code: 'blockers', values: { count: '2' } } },
      null,
    ]);
  });

  it('shows several pull requests with their stages, the open release, an unknown reason and the revert', async () => {
    await glancePage({ all: true, glance: (_w, row) => ({ ...fixture('pulls'), task: row }) });
    await cards();
    // the full list orders the cards newest first: each by what it is
    const all = screen.getAllByTestId('glance.pull');
    const reverted = all.find((node) => within(node).queryByTestId('glance.pull.reverted') !== null);
    const draft = all.find((node) => node.dataset.state === 'draft');
    const done = all.find((node) => node !== reverted && node.dataset.state === 'merged');
    expect(draft).toHaveAttribute('data-state', 'draft');
    // merged: develop and staging contain it, main not yet, with the open release pull request
    expect(done).toHaveAttribute('data-state', 'merged');
    expect(within(done!).queryByTestId('glance.pull.ready')).toBeNull();
    const stages = within(done!).getAllByTestId('glance.stage');
    expect(stages.map((node) => [node.dataset.branch, node.dataset.state])).toEqual([
      ['develop', 'reached'],
      ['staging', 'reached'],
      ['main', 'outstanding'],
    ]);
    expect(within(stages[0]!).getByTestId('glance.stage.word')).toHaveTextContent('Contained');
    expect(within(stages[0]!).getByTestId('glance.stage.via')).toHaveTextContent('merged into it');
    expect(within(stages[1]!).getByTestId('glance.stage.via')).toHaveTextContent('with the release');
    expect(within(stages[1]!).getByTestId('glance.stage.release')).toHaveTextContent('Release #11');
    expect(within(stages[2]!).getByTestId('glance.stage.word')).toHaveTextContent('Not yet');
    const release = within(stages[2]!).getByTestId('glance.stage.release');
    expect(release).toHaveTextContent('Release #13 open');
    expect(release).toHaveAttribute('href', 'https://github.com/dfxswiss/agent/pull/13');
    // the stepper is an ordered list with its name
    expect(within(done!).getByRole('list', { name: 'Where the change is' }).tagName).toBe('OL');
    // reverted: the pull request that took it back; unknown stages with the reason in words
    const back = within(reverted!).getByTestId('glance.pull.reverted');
    expect(back).toHaveTextContent('The change was taken back');
    expect(within(back).getByTestId('glance.pull.reverted.link')).toHaveTextContent('Reverted by #5');
    expect(within(back).getByTestId('glance.pull.reverted.link')).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/app/pull/5',
    );
    const unknown = within(reverted!).getAllByTestId('glance.stage')[1]!;
    expect(unknown).toHaveAttribute('data-state', 'unknown');
    expect(within(unknown).getByTestId('glance.stage.word')).toHaveTextContent('Not known');
    expect(within(unknown).getByTestId('glance.stage.reason')).toHaveTextContent(
      "the platform cannot read the repository's branches yet",
    );
  });

  it.each([
    [
      'develop only',
      [DEVELOP, stage('staging', 'outstanding'), stage('main', 'outstanding')],
      ['reached', 'outstanding', 'outstanding'],
    ],
    [
      'staging',
      [
        DEVELOP,
        stage('staging', 'reached'),
        stage('main', 'outstanding', {
          release_pull: {
            number: 20,
            url: 'https://github.com/dfxswiss/agent/pull/20',
            state: 'draft',
            merged_at: null,
          },
        }),
      ],
      ['reached', 'reached', 'outstanding'],
    ],
    ['production', [DEVELOP, stage('staging', 'reached'), stage('main', 'reached')], ['reached', 'reached', 'reached']],
  ])('shows a change merged and contained in %s', async (_name, stages, states) => {
    await glancePage({
      all: true,
      glance: (w, row) => base(w, row, { pulls: [merged(30, stages)], pulls_total: 1 }),
    });
    await cards();
    const shownStages = screen.getAllByTestId('glance.stage');
    expect(shownStages.map((node) => node.dataset.state)).toEqual(states);
    // every stage tells its state in words beside its mark
    for (const [index, node] of shownStages.entries())
      expect(within(node).getByTestId('glance.stage.word')).toHaveTextContent(
        { reached: 'Contained', outstanding: 'Not yet', unknown: 'Not known' }[states[index]!]!,
      );
    if (states[1] === 'outstanding')
      expect(within(shownStages[1]!).getByTestId('glance.stage.none')).toHaveTextContent('No release open');
    if (states[2] === 'outstanding' && states[1] === 'reached')
      expect(within(shownStages[2]!).getByTestId('glance.stage.release')).toHaveTextContent('Release #20 in draft');
  });

  it('shows every reason of an unknown stage in words', async () => {
    const reasons = [
      'base_not_listed',
      'reader_not_configured',
      'throttled',
      'not_installed',
      'forbidden',
      'alias_unmapped',
      'compare_failed',
      'merge_commit_unknown',
      'history_rewritten',
      'carrier_unknown',
      'not_checked',
    ];
    await glancePage({
      all: true,
      glance: (w, row) =>
        base(w, row, {
          pulls: [
            merged(
              40,
              reasons.slice(0, 8).map((reason, index) => stage(`b${index}`, 'unknown', { reason })),
            ),
            merged(
              41,
              reasons.slice(8).map((reason, index) => stage(`c${index}`, 'unknown', { reason })),
            ),
          ],
          pulls_total: 2,
        }),
    });
    await cards();
    const texts = screen.getAllByTestId('glance.stage.reason').map((node) => node.textContent);
    expect(texts).toHaveLength(reasons.length);
    for (const text of texts) expect(text).not.toMatch(/_/);
  });

  it('shows when the hub last checked a stage it has not reached, and no check time for a reached one', async () => {
    await glancePage({ all: true, glance: (_w, row) => ({ ...fixture('carrier-unknown'), task: row }) });
    await cards();
    const [develop, staging, main] = screen.getAllByTestId('glance.stage');
    expect(within(develop!).queryByTestId('glance.stage.checked')).toBeNull();
    expect(within(staging!).queryByTestId('glance.stage.checked')).toBeNull();
    expect(main).toHaveAttribute('data-state', 'unknown');
    expect(within(main!).getByTestId('glance.stage.reason')).toHaveAttribute('data-reason', 'carrier_unknown');
    expect(within(main!).getByTestId('glance.stage.reason')).toHaveTextContent(
      'the commit that brought the change to the branch before is not known',
    );
    const checked = within(main!).getByTestId('glance.stage.checked');
    expect(checked).toHaveTextContent(/^checked/);
    expect(within(checked).getByTestId('glance.stage.checked.at')).toBeInTheDocument();
  });

  it('shows the check time of an outstanding stage', async () => {
    await glancePage({
      all: true,
      glance: (w, row) =>
        base(w, row, {
          pulls: [merged(31, [DEVELOP, stage('staging', 'outstanding'), stage('main', 'outstanding')])],
          pulls_total: 1,
        }),
    });
    await cards();
    expect(screen.getAllByTestId('glance.stage.checked')).toHaveLength(2);
  });
});

describe('a task that waits for a computer, for a plain member (not an admin)', () => {
  /** The glance of a task that waits for a computer of its workgroup (`device_missing`, next step `assign`). */
  const deviceMissing = (w: TaskWorld, row: TaskRow): Json => ({
    ...fixture('no-pull'),
    task: row,
    attention: {
      ...asking(w, 'question', 'answer'),
      reason: 'device_missing',
      next_action: 'assign',
      situation: 'decision',
    },
    waiting: { ...(fixture('no-pull').waiting as Json), reason: 'device_missing', action: 'assign' },
  });

  it('lets a member of a private organization, who writes the workgroup, assign a computer', async () => {
    // every member writes the default workgroup; in a private organization that is enough to assign (TaskScreen)
    await glancePage({ member: true, glance: deviceMissing });
    await shown();
    const card = screen.getByTestId('glance.waiting');
    expect(card).toHaveAttribute('data-action', 'assign');
    expect(within(card).getByTestId('attention.assign')).toHaveAttribute('href', expect.stringMatching(/\/devices$/));
    expect(within(card).queryByTestId('attention.assign.hint')).toBeNull();
  });

  it('shows a member of a shared organization, who writes but may not assign, the hint to the administrators', async () => {
    await glancePage({ member: true, private: false, glance: deviceMissing });
    await shown();
    const card = screen.getByTestId('glance.waiting');
    expect(within(card).getByTestId('attention.assign.hint')).toHaveTextContent(
      'The administrators of the organization have been asked',
    );
    expect(within(card).queryByTestId('attention.assign')).toBeNull();
  });
});

describe('the full list of the pull requests (/o/:org/t/:task/pulls)', () => {
  /** `count` open pull requests, the newest (highest number) first as the hub orders them. */
  const many = (count: number): Json[] =>
    Array.from({ length: count }, (_, index) => {
      const number = 100 + count - index;
      return {
        ...DRAFT,
        number,
        title: `01930003 - Change ${number}`,
        url: `https://github.com/dfxswiss/agent/pull/${number}`,
        // a day after the merged pull request of the fixture, one minute apart
        created_at: `2026-11-22T10:${String(number - 100).padStart(2, '0')}:00.000Z`,
      };
    });

  it('reads the task, then lists every pull request the hub answered, with the way back and the cut', async () => {
    const { t, router } = await glancePage({
      all: true,
      glance: (w, row) => base(w, row, { pulls: [merged(30, [DEVELOP]), ...many(11)], pulls_total: 130 }),
      linked: [{ repo: 'dfxswiss/agent', number: 111 }],
    });
    const page = await screen.findByTestId('glance.pulls.page');
    await waitFor(() => expect(screen.getAllByTestId('glance.pull').length).toBeGreaterThan(0));
    expect(page).toHaveAttribute('data-calm-page', 'full-list');
    // the task's row was not in the store: the page read it first
    expect(t.client.of(`GET /v1/tasks/${TASK}`).length).toBeGreaterThan(0);
    expect(screen.getByTestId('glance.pulls.page.title')).toHaveTextContent('Pull requests of the task');
    await waitFor(() => expect(screen.getAllByTestId('glance.pull')).toHaveLength(12));
    expect(screen.getByTestId('glance.pulls.page.count')).toHaveTextContent('12');
    expect(screen.getByTestId('glance.pulls.cut')).toHaveTextContent('The newest 12 of 130 are shown.');
    expect(page).not.toHaveTextContent('is not necessarily deployed');
    expect(explained('glance.pulls.page.info')).toBe('A branch that contains the change is not necessarily deployed.');
    // the hub's order, newest first: the merged one (created earlier) comes last
    expect(screen.getAllByTestId('glance.pull').map((node) => node.dataset.number)).toEqual([
      ...Array.from({ length: 11 }, (_, index) => String(111 - index)),
      '30',
    ]);
    // the cards are the head's: stages for the merged one, and every card with its state and conflict state, also
    // for a pull request the tab lists
    expect(screen.getAllByTestId('glance.stage')).toHaveLength(1);
    const cards = screen.getAllByTestId('glance.pull');
    expect(within(cards[0]!).getByTestId('glance.pull.state')).toHaveTextContent('Draft');
    expect(within(cards[0]!).getByTestId('glance.pull.mergeable')).toHaveTextContent('Conflict');
    expect(within(cards[11]!).getByTestId('glance.pull.state')).toHaveTextContent('Merged');
    const back = screen.getByTestId('glance.pulls.page.back');
    expect(back).toHaveTextContent('Back to the task');
    expect(back).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    // oldest first, in the address
    fireEvent.change(screen.getByTestId('glance.pulls.page.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(router.state.location.search).toBe('?sort=oldest'));
    expect(screen.getAllByTestId('glance.pull')[0]).toHaveAttribute('data-number', '30');
  });

  it('orders pull requests opened at the same time by their number', async () => {
    const same = '2026-11-22T10:00:00.000Z';
    const pulls = [
      { ...DRAFT, number: 7, created_at: same },
      { ...DRAFT, number: 9, created_at: same },
      { ...DRAFT, number: 8, created_at: same },
    ];
    await glancePage({ all: true, glance: (w, row) => base(w, row, { pulls, pulls_total: 3 }) });
    await waitFor(() => expect(screen.getAllByTestId('glance.pull')).toHaveLength(3));
    expect(screen.getAllByTestId('glance.pull').map((node) => node.dataset.number)).toEqual(['9', '8', '7']);
    fireEvent.change(screen.getByTestId('glance.pulls.page.sort'), { target: { value: 'oldest' } });
    await waitFor(() =>
      expect(screen.getAllByTestId('glance.pull').map((node) => node.dataset.number)).toEqual(['7', '8', '9']),
    );
  });

  it('searches by repository, number, title and branch', async () => {
    await glancePage({
      all: true,
      search: '#q=Change%20105',
      glance: (w, row) => base(w, row, { pulls: many(12), pulls_total: 12 }),
    });
    await screen.findByTestId('glance.pulls.page');
    await waitFor(() => expect(screen.getAllByTestId('glance.pull')).toHaveLength(1));
    expect(screen.getByTestId('glance.pull')).toHaveAttribute('data-number', '105');
    // the whole list was read: no cut
    expect(screen.queryByTestId('glance.pulls.cut')).toBeNull();
  });

  it('says that the task has no pull request yet', async () => {
    await glancePage({ all: true });
    // first while the glance is read, then the answer
    expect(await screen.findByTestId('glance.pulls.page.empty')).toHaveAttribute('data-state', 'loading');
    await waitFor(() =>
      expect(screen.getByTestId('glance.pulls.page.empty')).toHaveTextContent('This task has no pull request yet.'),
    );
    expect(screen.getByTestId('glance.pulls.page.empty')).toHaveAttribute('data-state', 'ready');
  });

  it('says that the overview is not available while the hub has no glance (404)', async () => {
    await glancePage({ all: true, glance: null });
    const empty = await screen.findByTestId('glance.pulls.page.empty');
    await waitFor(() => expect(empty).toHaveAttribute('data-state', 'off'));
    expect(empty).toHaveTextContent("The overview of the task's pull requests is not available.");
  });

  it('names a failed re-read and keeps the last list', async () => {
    let fail = false;
    const { t } = await glancePage({
      all: true,
      glance: (w, row) => {
        if (fail) throw new HubError('unavailable', 503);
        return base(w, row, { pulls: many(2), pulls_total: 2 });
      },
    });
    await waitFor(() => expect(screen.getAllByTestId('glance.pull')).toHaveLength(2));
    fail = true;
    act(() =>
      putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, last_activity_at: '2026-11-21T11:00:00.000Z' }]),
    );
    expect(await screen.findByTestId('glance.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('glance.pull')).toHaveLength(2);
  });

  it('shows the reason when the task cannot be read, and reads it again on request', async () => {
    let fail = true;
    await glancePage({
      all: true,
      before: (w) =>
        w.client.on(`GET /v1/tasks/${TASK}`, () => {
          if (fail) throw new HubError('unavailable', 503);
          return { task: taskRow(w, { task_id: TASK }), sessions: [], transitions: [] };
        }),
    });
    await screen.findByTestId('glance.pulls.error');
    expect(screen.queryByTestId('glance.pulls.page')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    expect(await screen.findByTestId('glance.pulls.page')).toBeInTheDocument();
  });

  it('waits for the task while it is read', async () => {
    await glancePage({
      all: true,
      before: (w) => w.client.on(`GET /v1/tasks/${TASK}`, () => new Promise(() => undefined)),
    });
    expect(await screen.findByTestId('glance.pulls.loading')).toHaveTextContent(/./);
  });
});

describe('live', () => {
  it('reads the glance again on a frame of the task and shows the new state', async () => {
    let state = 'executing';
    const { t } = await glancePage({
      glance: (w, row) => base(w, row, { last_step: { ...(base(w, row).last_step as Json), state } }),
    });
    await shown();
    expect(stepState()).toHaveAttribute('data-state', 'executing');
    const before = glanceReads(t);
    state = 'succeeded';
    act(() => putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, state: 'closed' }]));
    await waitFor(() => expect(stepState()).toHaveAttribute('data-state', 'succeeded'));
    expect(glanceReads(t)).toBe(before + 1);
  });

  it('reads the glance again on a frame `pulls` of its organization, which names no task', async () => {
    let state = 'executing';
    const { t } = await glancePage({
      glance: (w, row) => base(w, row, { last_step: { ...(base(w, row).last_step as Json), state } }),
    });
    await shown();
    const before = glanceReads(t);
    state = 'succeeded';
    // the frame of another organization reads nothing; several of this one are one read, and a stream of them delays none
    act(() => frames.pulls(t.store, { org_id: 'another' }));
    for (let count = 0; count < 5; count += 1) act(() => frames.pulls(t.store, { org_id: t.org }));
    await new Promise((resolve) => setTimeout(resolve, GLANCE_PULLS_MS / 2));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(stepState()).toHaveAttribute('data-state', 'succeeded'));
    expect(glanceReads(t)).toBe(before + 1);
  });

  it('shows every answer, the first one too, while frames come faster than the hub answers', async () => {
    let running = 0;
    let most = 0;
    const { t } = await glancePage({
      route: async (w, row) => {
        most = Math.max(most, ++running);
        await new Promise((resolve) => setTimeout(resolve, 400));
        running -= 1;
        return { glance: base(w, row, { last_step: { ...(base(w, row).last_step as Json), state: 'executing' } }) };
      },
    });
    for (let count = 0; count < 6; count += 1) {
      act(() => frames.pulls(t.store, { org_id: t.org }));
      await act(() => new Promise((resolve) => setTimeout(resolve, 300)));
    }
    // the last frame is 300 ms old and the stream of them never paused
    expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'ready');
    expect(stepState()).toHaveAttribute('data-state', 'executing');
    expect(most).toBe(1);
    expect(glanceReads(t)).toBeGreaterThan(2);
  });

  it('reads nothing any more for a frame `pulls` once the page is left', async () => {
    const { t } = await glancePage();
    await shown();
    const before = glanceReads(t);
    act(() => frames.pulls(t.store, { org_id: t.org }));
    cleanup();
    await new Promise((resolve) => setTimeout(resolve, GLANCE_PULLS_MS * 1.5));
    expect(glanceReads(t)).toBe(before);
  });

  it('keeps the last state after a failed re-read, says so and reads again on request', async () => {
    let fail = false;
    const { t } = await glancePage({
      glance: (w, row) => {
        if (fail) throw new HubError('unavailable', 503);
        return base(w, row);
      },
    });
    await shown();
    fail = true;
    act(() =>
      putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, last_activity_at: '2026-11-21T11:00:00.000Z' }]),
    );
    const failed = await screen.findByTestId('glance.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    // below the head, before the tabs
    const order = [...screen.getByTestId('task.screen').querySelectorAll('[data-testid]')].map(
      (node) => (node as HTMLElement).dataset.testid,
    );
    expect(order.indexOf('glance.failed')).toBeLessThan(order.indexOf('task.tabs'));
    expect(stepState()).toHaveTextContent('Done');
    fail = false;
    fireEvent.click(screen.getByTestId('glance.retry'));
    await waitFor(() => expect(screen.queryByTestId('glance.failed')).toBeNull());
  });
});

describe('edges', () => {
  it.each([[{ glance: { state: 'paused' } }], ['no object']])(
    'keeps the head of before for an answer off the contract',
    async (answer) => {
      await glancePage({ route: () => answer });
      await waitFor(() => expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'off'));
    },
  );

  it('says in words what is not known: the workgroup, the starter, and leaves out the number and the runtime', async () => {
    await glancePage({ unnamed: true, task: { number: undefined, runtime_ms: null, runtime_since: null } });
    await shown();
    expect(screen.getByTestId('task.subline.workgroup').textContent).not.toBe('');
    expect(screen.getByTestId('task.subline').textContent).not.toMatch(/#42/);
    expect(screen.queryByTestId('task.runtime')).toBeNull();
    expect(screen.getByTestId('task.details.created-by').textContent).not.toBe('');
  });

  it('shows a wait without a record and without a next step', async () => {
    await glancePage({
      glance: (w, row) =>
        base(w, row, { state: 'waiting', waiting: { ...(fixture('no-pull').waiting as Json), action: null } }),
    });
    await shown();
    const card = screen.getByTestId('glance.waiting');
    expect(card).toHaveAttribute('data-action', '');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('Waiting for a decision');
    expect(within(card).queryByTestId('glance.waiting.person')).toBeNull();
    expect(within(card).queryByTestId('attention.question')).toBeNull();
  });

  it('shows the question without controls where the record names no next step', async () => {
    const { t } = await glancePage({
      glance: (w, row) => ({
        ...fixture('no-pull'),
        task: row,
        attention: { ...asking(w, 'question', 'answer'), next_action: null, waits_for: null },
      }),
    });
    askedOperation(t, 'human.question', 'Which branch?');
    await shown();
    const card = screen.getByTestId('glance.waiting');
    expect(await within(card).findByTestId('attention.question')).toHaveTextContent('Which branch?');
    expect(within(card).queryByTestId('attention.answer')).toBeNull();
  });

  it('shows no question for a wait that asks none', async () => {
    await glancePage({
      glance: (w, row) => ({
        ...fixture('no-pull'),
        task: row,
        attention: { ...asking(w, 'question', 'answer'), reason: 'connection_missing', next_action: null },
        waiting: { ...(fixture('no-pull').waiting as Json), reason: 'connection_missing', action: 'connect' },
      }),
    });
    await shown();
    const card = screen.getByTestId('glance.waiting');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('GitHub must be connected');
    expect(within(card).queryByTestId('attention.question')).toBeNull();
  });

  it('names a pull request without a title', async () => {
    await glancePage({
      all: true,
      glance: (w, row) => base(w, row, { pulls: [{ ...DRAFT, title: '' }], pulls_total: 1 }),
    });
    await cards();
    expect(screen.getByTestId('glance.pull.title')).toHaveTextContent('Without a title');
  });

  it('shows the answer of the read that runs and reads once more after all frames that came meanwhile', async () => {
    const pending: { resolve: (value: unknown) => void; reject: (error: unknown) => void }[] = [];
    const { t, row } = await glancePage({
      route: () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
    });
    /** Frames of both kinds, each long enough after the one before to ask for a read of its own. */
    const burst = async (minute: number) => {
      for (let count = 0; count < 2; count += 1) {
        const at = `2026-11-21T11:0${minute}:0${count}.000Z`;
        act(() => putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, last_activity_at: at }]));
        act(() => frames.pulls(t.store, { org_id: t.org }));
        await act(() => new Promise((resolve) => setTimeout(resolve, GLANCE_PULLS_MS * 1.5)));
      }
    };
    const at = (state: string): Json => ({
      glance: base(t, row, { last_step: { ...(base(t, row).last_step as Json), state } }),
    });
    await waitFor(() => expect(pending).toHaveLength(1));
    await burst(0);
    expect(pending).toHaveLength(1);
    await act(async () => pending[0]!.resolve(at('executing')));
    await shown();
    expect(stepState()).toHaveAttribute('data-state', 'executing');
    expect(pending).toHaveLength(2);
    // a read that fails is followed by the one the frames asked for as well
    await burst(1);
    expect(pending).toHaveLength(2);
    await act(async () => pending[1]!.reject(new HubError('unavailable', 503)));
    expect(screen.getByTestId('glance.failed')).toBeInTheDocument();
    expect(pending).toHaveLength(3);
    await act(async () => pending[2]!.resolve(at('succeeded')));
    expect(stepState()).toHaveAttribute('data-state', 'succeeded');
    expect(screen.queryByTestId('glance.failed')).toBeNull();
    // no frame came since: nothing follows
    await act(() => new Promise((resolve) => setTimeout(resolve, GLANCE_PULLS_MS * 1.5)));
    expect(pending).toHaveLength(3);
    // what runs when the page is left is shown nowhere, and nothing follows it
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(pending).toHaveLength(4));
    await burst(2);
    cleanup();
    await act(async () => pending[3]!.resolve(at('failed')));
    expect(pending).toHaveLength(4);
  });
});

describe('one presentation', () => {
  it('shows every piece of the glance once: the figures on the tab "Details", the pull requests as one table', async () => {
    await glancePage({ glance: (w, row) => base(w, row, { pulls: [DRAFT], pulls_total: 1 }) });
    await shown();
    const summary = await screen.findByTestId('task.details.summary');
    expect(within(summary).getByTestId('task.details.created-by')).toBeInTheDocument();
    expect(within(summary).getByTestId('task.details.changed')).toBeInTheDocument();
    // the consumption figure: its tokens, the card's runtime is the task's
    const consumption = await within(summary).findByTestId('task.details.consumption.link');
    expect(consumption).toHaveTextContent('6,500 tokens');
    expect(await within(summary).findByTestId('task.details.charges.link')).toHaveTextContent('$1.23');
    expect(screen.getAllByText('$1.23')).toHaveLength(1);
    expect(screen.getAllByText(/^Runtime$/)).toHaveLength(1);
    expect(screen.queryByText(/^Cost so far$/)).toBeNull();
    expect(screen.getAllByTestId('task.details.agent')).toHaveLength(1);
    // the cards of the pull requests stand on their full list only: the tab is the one table with the way to them
    expect(screen.queryByTestId('glance.pull')).toBeNull();
    fireEvent.click(screen.getByTestId('task.tabs.pulls'));
    expect(await screen.findByTestId('task.pulls.stages')).toBeInTheDocument();
    expect(screen.queryByTestId('glance.pull')).toBeNull();
    expect(screen.queryByTestId('task.details.summary')).toBeNull();
  });
});

describe('German', () => {
  it('speaks German', async () => {
    await glancePage({
      locale: 'de',
      search: '?tab=pulls',
      glance: (_w, row) => ({ ...fixture('pulls'), task: row, state: 'waiting' }),
    });
    await shown();
    expect(screen.getByTestId('task.pulls.stages')).toHaveTextContent('Wo jede Änderung steht');
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    expect(await screen.findByTestId('task.details.step')).toBeInTheDocument();
    expect(screen.getByTestId('task.details.summary').textContent).toContain('Letzter Schritt');
  });

  it('names the stages of the cards in German', async () => {
    await glancePage({ locale: 'de', all: true, glance: (_w, row) => ({ ...fixture('pulls'), task: row }) });
    await cards();
    expect(screen.getAllByTestId('glance.stage.via')[0]).toHaveTextContent('hineingemergt');
    expect(screen.getAllByTestId('glance.stage.reason')[0]).toHaveTextContent(
      'die Plattform kann die Branches des Repositorys noch nicht lesen',
    );
    expect(screen.getByTestId('glance.pulls.page').textContent).not.toMatch(/ß/);
  });
});
