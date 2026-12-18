// The head of the task page with the task at a glance (`GET /v1/tasks/{task}/glance`, contracts/changes/TASK-GLANCE.md;
// `ui/screens/task/glance/`) in jsdom against the core task world and the shared contract fixtures
// (`contracts/fixtures/api/task-glance.response/valid/*.json`) with variants of them: the page as before without a
// glance (404, a failed first read), what the task is, its state words with icons (working, waiting, done, failed),
// the waiting question and approval with their controls, the figures, no pull request, one open pull request, several,
// merged on develop only, on staging, on main, reverted, an unknown stage with its reason, more than ten, the live
// reload on the task's frames, a failed re-read, the tab "Details" without the fields the head shows, and German.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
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
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { glanceOf } from '../../src/core/tasks/glance';
import { GlancePullsScreen } from '../../src/ui/screens/task/glance/GlancePullsScreen';
import { GLANCE_SETTLE_MS } from '../../src/ui/screens/task/glance/useGlance';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { consumptionBody } from '../core/consumption/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { mount, TASK, verified } from './chat-world';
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

/** Waits for the glance in the head. */
const shown = () => screen.findByTestId('glance');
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
});

describe('without a glance', () => {
  it('keeps the head of before when the hub has no glance (404)', async () => {
    const { t } = await glancePage({ glance: null });
    await waitFor(() => expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'off'));
    expect(screen.queryByTestId('glance')).toBeNull();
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
    expect(screen.queryByTestId('glance')).toBeNull();
    expect(screen.getByTestId('task.state')).toBeInTheDocument();
  });
});

describe('what the task is and what it does', () => {
  it('names where the task belongs, its title, its starter, its state with the last step and its figures', async () => {
    const { t } = await glancePage({
      glance: (w, row) =>
        base(w, row, {
          model_id: 'claude-opus-5-5',
          subagents: { active: 1, total: 3 },
          usage: { ...(fixture('no-pull').usage as Json), value_micro_usd: 2_500_000 },
        }),
    });
    await shown();
    expect(screen.getByTestId('task.screen')).toHaveAttribute('data-glance', 'ready');
    // 1. what the task is
    expect(screen.getByTestId('glance.where')).toHaveTextContent('Research');
    expect(screen.getByTestId('glance.workgroup')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}`);
    expect(screen.getByTestId('glance.key')).toHaveTextContent('Task #42');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Review the invoices');
    expect(screen.getByTestId('glance.owner')).toHaveTextContent('Started by Ada Lovelace');
    // a long name without a space breaks inside its line, so a phone's page never scrolls sideways (06-web.md 12.3c, C12)
    expect(screen.getByTestId('glance.owner').className).toContain('min-w-0 [overflow-wrap:anywhere]');
    expect(screen.getByTestId('glance.created.toggle')).toBeInTheDocument();
    // 2. the state: the design's status ring and a word, how long, the last step as a link to the operation
    const word = screen.getByTestId('glance.state.word');
    expect(word).toHaveTextContent('Working');
    expect(word).toHaveAttribute('data-tone', 'busy');
    expect(word.querySelector('svg[data-ring="work"]')).not.toBeNull();
    expect(screen.getByTestId('glance.since')).toHaveTextContent(/^for /);
    expect(screen.getByTestId('glance.since.exact')).toHaveTextContent('In this state since');
    const step = screen.getByTestId('glance.step.link');
    expect(step).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=operations&op=${OP}`);
    expect(screen.getByTestId('glance.step.state')).toHaveTextContent('Done');
    // 3. the figures
    expect(screen.getByTestId('glance.runtime')).toHaveTextContent('1 h 23 min');
    // what the task really cost: the charges total, not the glance's comparison value
    expect(await screen.findByTestId('glance.cost.link')).toHaveTextContent('$1.23');
    expect(screen.getByTestId('glance.cost.link')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=charges`);
    // the model as a link to its one place, the head of the conversation (06-web.md section 12.3b: a link whose label
    // is the one figure of the place it leads to)
    const model = screen.getByTestId('glance.model.link');
    expect(model).toHaveTextContent('Opus 5.5');
    expect(model).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=chat`);
    expect(model).toHaveAttribute('data-place', 'chat');
    expect(screen.getByTestId('glance.subagents')).toHaveTextContent('1 of 3');
    // nothing waits: no card
    expect(screen.queryByTestId('glance.waiting')).toBeNull();
    // the runtime is a figure of the glance, not a line of the head any more
    expect(screen.queryByTestId('task.runtime')).toBeNull();
  });

  it.each([
    ['done', 'Done', 'good', 'ok'],
    ['failed', 'Failed', 'bad', 'bad'],
    ['waiting', 'Waiting', 'warn', 'wait'],
  ])('tells the state %s by a word and a ring', async (state, text, tone, ring) => {
    await glancePage({
      glance: (w, row) => base(w, row, { state, last_step: null, model_id: null, subagents: { active: 0, total: 0 } }),
    });
    const word = (await shown()) && screen.getByTestId('glance.state.word');
    expect(word).toHaveTextContent(text);
    expect(word).toHaveAttribute('data-tone', tone);
    expect(word.querySelector(`svg[data-ring="${ring}"]`)).not.toBeNull();
    expect(screen.getByTestId('glance.step.none')).toHaveTextContent('No step yet');
    expect(screen.getByTestId('glance.subagents')).toHaveTextContent('None');
  });

  it('links the model chosen for the task to the tab "Details" while no main session runs', async () => {
    const { t } = await glancePage({
      task: { main_session_id: null },
      glance: (w, row) => base(w, row, { model_id: null }),
    });
    await shown();
    const model = screen.getByTestId('glance.model.link');
    expect(model).toHaveTextContent("The owner's default");
    expect(model).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=details`);
    expect(model).toHaveAttribute('data-place', 'details');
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
    const card = screen.getByTestId('glance.waiting');
    // the most prominent part: right below the title, before the state
    const order = [...screen.getByTestId('glance').querySelectorAll('[data-testid]')].map(
      (node) => (node as HTMLElement).dataset.testid,
    );
    expect(order.indexOf('glance.waiting')).toBeLessThan(order.indexOf('glance.state'));
    expect(card).toHaveAttribute('data-action', 'answer');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('The agent asks a question');
    expect(within(card).getByTestId('glance.waiting.person')).toHaveTextContent('It waits for you');
    expect(await within(card).findByTestId('attention.question')).toHaveTextContent('Which branch?');
    fireEvent.change(within(card).getByTestId('attention.answer'), { target: { value: 'main' } });
    fireEvent.click(within(card).getByTestId('attention.answer.send'));
    expect(await within(card).findByTestId('attention.sent')).toBeInTheDocument();
    expect(await sent(t)).toEqual(['main']);
    expect(screen.getByTestId('glance.state.word')).toHaveTextContent('Waiting');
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

describe('the pull requests', () => {
  it('says that there is none yet', async () => {
    await glancePage();
    await shown();
    const pulls = screen.getByTestId('glance.pulls');
    expect(within(pulls).getByRole('heading', { level: 2 })).toHaveTextContent('Pull requests');
    expect(screen.getByTestId('glance.pulls.count')).toHaveTextContent('none yet');
    expect(screen.getByTestId('glance.pulls.none')).toHaveTextContent('This task has no pull request yet.');
    expect(pulls).toHaveAttribute('data-total', '0');
  });

  it('shows one open pull request with its state, author, reviews, CI and merge state', async () => {
    await glancePage({ glance: (w, row) => base(w, row, { pulls: [DRAFT], pulls_total: 1 }) });
    await shown();
    expect(screen.getByTestId('glance.pulls.count')).toHaveTextContent('1 pull request');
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
    // the head is the one place of the state word and the conflict state (Review 2 of #1245)
    expect(within(pull).getByTestId('glance.pull.state')).toHaveTextContent('Draft');
    expect(within(pull).getByTestId('glance.pull.mergeable')).toHaveTextContent('Conflict');
    expect(within(pull).getByTestId('glance.pull.mergeable')).toHaveAttribute('data-tone', 'bad');
    expect(within(pull).getByTestId('glance.pull.author')).toHaveTextContent(/^by /);
    // an open pull request has no stages
    expect(within(pull).queryByTestId('glance.stages')).toBeNull();
    expect(within(pull).queryByTestId('glance.pull.ready')).toBeNull();
  });

  it('keeps the state words on the card also for a pull request the tab lists, and the tab row leaves them out', async () => {
    // the tab's link names the repository as GitHub spells it; the glance names it in lower case
    await glancePage({
      search: '?tab=pulls',
      glance: (w, row) => base(w, row, { pulls: [{ ...MERGED, number: 30 }], pulls_total: 1 }),
      linked: [
        { repo: 'DFXswiss/agent', number: 30, outcome: 'merged' },
        { repo: 'dfxswiss/agent', number: 99, outcome: 'closed' },
      ],
    });
    await shown();
    const card = screen.getByTestId('glance.pull');
    expect(within(card).getByTestId('glance.pull.state')).toHaveTextContent('Merged');
    expect(within(card).queryByTestId('glance.pull.mergeable')).toBeNull();
    const rows = await screen.findAllByTestId('pulls.item');
    await waitFor(() => expect(rows).toHaveLength(2));
    const listed = rows.find((row) => row.dataset.pull?.endsWith('#30'))!;
    const other = rows.find((row) => row.dataset.pull?.endsWith('#99'))!;
    // the row of the pull request the head lists: no state word and no conflict state; the rest of the row stays
    expect(listed).toHaveAttribute('data-glance', 'yes');
    expect(within(listed).queryByTestId('pulls.state')).toBeNull();
    expect(within(listed).queryByTestId('pulls.conflict')).toBeNull();
    expect(within(listed).getByTestId('pulls.details.toggle')).toBeInTheDocument();
    // a pull request the head does not list keeps its state word on the tab
    expect(other).toHaveAttribute('data-glance', 'no');
    expect(within(other).getByTestId('pulls.state')).toHaveAttribute('data-state', 'closed');
  });

  it('trims only the rows of the pull requests the head shows, not those beyond its first ten', async () => {
    // eleven pull requests in the hub's order: the head shows the first ten, the eleventh is only on the full list
    const pulls = Array.from({ length: 11 }, (_, index) => ({
      ...DRAFT,
      state: 'open',
      number: 200 + index,
      url: `https://github.com/dfxswiss/agent/pull/${200 + index}`,
    }));
    await glancePage({
      search: '?tab=pulls',
      glance: (w, row) => base(w, row, { pulls, pulls_total: 11 }),
      linked: [
        { repo: 'dfxswiss/agent', number: 200, watch: 'conflict' },
        { repo: 'dfxswiss/agent', number: 210, watch: 'conflict' },
      ],
    });
    await shown();
    expect(screen.getAllByTestId('glance.pull')).toHaveLength(10);
    const rows = await screen.findAllByTestId('pulls.item');
    await waitFor(() => expect(rows).toHaveLength(2));
    const first = rows.find((row) => row.dataset.pull?.endsWith('#200'))!;
    const eleventh = rows.find((row) => row.dataset.pull?.endsWith('#210'))!;
    // on the head: the row leaves its state word and conflict state to the card
    expect(first).toHaveAttribute('data-glance', 'yes');
    expect(within(first).queryByTestId('pulls.state')).toBeNull();
    expect(within(first).queryByTestId('pulls.conflict')).toBeNull();
    // not on the head: no card shows them on this page, so the row keeps both
    expect(eleventh).toHaveAttribute('data-glance', 'no');
    expect(within(eleventh).getByTestId('pulls.state')).toHaveAttribute('data-state', 'open');
    expect(within(eleventh).getByTestId('pulls.conflict')).toHaveAttribute('data-conflict', 'conflict');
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
      glance: (w, row) => base(w, row, { pulls: [{ ...DRAFT, state: 'open', mergeable }], pulls_total: 1 }),
    });
    await shown();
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
    await shown();
    const [first, second] = screen.getAllByTestId('glance.pull');
    expect(within(first!).getByTestId('glance.pull.review1')).toHaveTextContent('Review 1 found defects');
    expect(within(first!).getByTestId('glance.pull.review2')).toHaveTextContent('Review 2 invalid');
    expect(within(first!).getByTestId('glance.pull.ci')).toHaveTextContent('CI failed');
    expect(within(first!).queryByTestId('glance.pull.ready')).toBeNull();
    expect(within(second!).getByTestId('glance.pull.review1')).toHaveTextContent('Review 1 on an older head');
    expect(within(second!).getByTestId('glance.pull.review2')).toHaveTextContent('Review 2 without a result');
    expect(within(second!).getByTestId('glance.pull.ci')).toHaveTextContent('CI passed');
    expect(within(second!).getByTestId('glance.pull.ready')).toHaveTextContent('Ready to merge');
  });

  it('shows several pull requests with their stages, the open release, an unknown reason and the revert', async () => {
    await glancePage({ glance: (_w, row) => ({ ...fixture('pulls'), task: row }) });
    await shown();
    expect(screen.getByTestId('glance.pulls.count')).toHaveTextContent('3 pull requests');
    const [draft, done, reverted] = screen.getAllByTestId('glance.pull');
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
    await glancePage({ glance: (w, row) => base(w, row, { pulls: [merged(30, stages)], pulls_total: 1 }) });
    await shown();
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
    await shown();
    const texts = screen.getAllByTestId('glance.stage.reason').map((node) => node.textContent);
    expect(texts).toHaveLength(reasons.length);
    for (const text of texts) expect(text).not.toMatch(/_/);
  });

  it('shows when the hub last checked a stage it has not reached, and no check time for a reached one', async () => {
    await glancePage({ glance: (_w, row) => ({ ...fixture('carrier-unknown'), task: row }) });
    await shown();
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
      glance: (w, row) =>
        base(w, row, {
          pulls: [merged(31, [DEVELOP, stage('staging', 'outstanding'), stage('main', 'outstanding')])],
          pulls_total: 1,
        }),
    });
    await shown();
    expect(screen.getAllByTestId('glance.stage.checked')).toHaveLength(2);
  });

  it('shows the newest ten and "Show all" as a link to the full list (calm pages C3, C4)', async () => {
    const pulls = Array.from({ length: 12 }, (_, index) => ({ ...DRAFT, number: 100 + index }));
    const { t } = await glancePage({ glance: (w, row) => base(w, row, { pulls, pulls_total: 130 }) });
    await shown();
    expect(screen.getAllByTestId('glance.pull')).toHaveLength(10);
    expect(screen.getByTestId('glance.pulls.count')).toHaveTextContent('130 pull requests');
    // no disclosure on the landing page: the full list is the sub-page with its own address
    expect(screen.queryByTestId('glance.pulls.more.toggle')).toBeNull();
    expect(screen.queryByTestId('glance.pulls.cut')).toBeNull();
    // the calm overview's list (`OverviewList`, no list markup of its own) and its link
    expect(screen.getByTestId('glance.pulls.list')).toHaveAttribute('data-calm-list', '');
    expect(screen.getAllByTestId('glance.pulls.list.item')).toHaveLength(10);
    const all = screen.getByTestId('glance.pulls.overview.show-all');
    expect(all).toHaveTextContent('Show all 130');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/pulls`);
  });

  it('offers no link to the full list while the page shows every pull request', async () => {
    const pulls = Array.from({ length: 10 }, (_, index) => ({ ...DRAFT, number: 100 + index }));
    await glancePage({ glance: (w, row) => base(w, row, { pulls, pulls_total: 10 }) });
    await shown();
    expect(screen.getAllByTestId('glance.pull')).toHaveLength(10);
    expect(screen.queryByTestId('glance.pulls.overview.show-all')).toBeNull();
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
    expect(page).toHaveTextContent('A branch that contains the change is not necessarily deployed.');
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
    let state = 'working';
    const { t } = await glancePage({ glance: (w, row) => base(w, row, { state }) });
    await shown();
    expect(screen.getByTestId('glance.state.word')).toHaveTextContent('Working');
    const before = glanceReads(t);
    state = 'done';
    act(() => putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, state: 'closed' }]));
    await waitFor(() => expect(screen.getByTestId('glance.state.word')).toHaveTextContent('Done'));
    expect(glanceReads(t)).toBe(before + 1);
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
    expect(screen.getByTestId('glance.state.word')).toHaveTextContent('Working');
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

  it('says in words what is not known: the organization, the workgroup, the starter, the runtime', async () => {
    await glancePage({ unnamed: true, task: { number: undefined, runtime_ms: null, runtime_since: null } });
    await shown();
    expect(screen.getByTestId('glance.org')).toHaveTextContent('Organization');
    expect(screen.getByTestId('glance.workgroup').textContent).not.toBe('');
    expect(screen.queryByTestId('glance.key')).toBeNull();
    expect(screen.getByTestId('glance.runtime')).toHaveTextContent('Not started');
    expect(screen.getByTestId('glance.owner').textContent).toMatch(/^Started by /);
  });

  it.each([
    ['refused (forbidden)', new HubError('forbidden', 403), 'hidden'],
    ['not known (not_found)', new HubError('not_found', 404), 'hidden'],
    ['failed', new HubError('unavailable', 503), 'error'],
  ])('shows a calm word as the cost when the charges are %s, never another figure', async (_name, failure, state) => {
    await glancePage({
      before: (w) =>
        w.client.on(`GET /v1/tasks/${TASK}/charges`, () => {
          throw failure;
        }),
    });
    await shown();
    const cost = screen.getByTestId('glance.cost.value');
    await waitFor(() => expect(cost).toHaveAttribute('data-state', state));
    expect(cost).toHaveTextContent(/^Not available$/);
    expect(screen.queryByTestId('glance.cost.link')).toBeNull();
  });

  it('says that the cost is being read while the charges load', async () => {
    let answer: (value: unknown) => void = () => undefined;
    await glancePage({
      before: (w) => w.client.on(`GET /v1/tasks/${TASK}/charges`, () => new Promise((resolve) => (answer = resolve))),
    });
    await shown();
    const cost = screen.getByTestId('glance.cost.value');
    expect(cost).toHaveAttribute('data-state', 'loading');
    expect(cost).toHaveTextContent('Being read…');
    await act(async () => answer({ sessions: [], total_micro_usd: 42_000_000, next_before: null }));
    expect(screen.getByTestId('glance.cost.link')).toHaveTextContent('$42.00');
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
    await glancePage({ glance: (w, row) => base(w, row, { pulls: [{ ...DRAFT, title: '' }], pulls_total: 1 }) });
    await shown();
    expect(screen.getByTestId('glance.pull.title')).toHaveTextContent('Without a title');
  });

  it('drops an older answer that arrives after a newer one', async () => {
    const pending: { resolve: (value: unknown) => void; reject: (error: unknown) => void }[] = [];
    const { t, row } = await glancePage({
      route: () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
    });
    const frame = (at: string) =>
      act(() => putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, last_activity_at: at }]));
    await waitFor(() => expect(pending).toHaveLength(1));
    frame('2026-11-21T11:00:00.000Z');
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => pending[1]!.resolve({ glance: base(t, row, { state: 'done' }) }));
    await act(async () => pending[0]!.resolve({ glance: base(t, row, { state: 'working' }) }));
    expect((await shown()) && screen.getByTestId('glance.state.word')).toHaveTextContent('Done');
    frame('2026-11-21T11:01:00.000Z');
    await waitFor(() => expect(pending).toHaveLength(3));
    frame('2026-11-21T11:02:00.000Z');
    await waitFor(() => expect(pending).toHaveLength(4));
    await act(async () => pending[3]!.resolve({ glance: base(t, row, { state: 'failed' }) }));
    await act(async () => pending[2]!.reject(new HubError('unavailable', 503)));
    expect(screen.getByTestId('glance.state.word')).toHaveTextContent('Failed');
    expect(screen.queryByTestId('glance.failed')).toBeNull();
  });
});

describe('one presentation', () => {
  it('leaves out of the tab "Details" what the head shows', async () => {
    await glancePage({ search: '?tab=details' });
    await shown();
    const summary = await screen.findByTestId('task.details.summary');
    expect(within(summary).queryByTestId('task.details.title')).toBeNull();
    expect(within(summary).queryByTestId('task.details.created-by')).toBeNull();
    expect(within(summary).getByTestId('task.details.changed')).toBeInTheDocument();
    // runtime and the charges total stand once, in the head: the consumption line keeps its comparison value
    const consumption = await within(summary).findByTestId('task.details.consumption.link');
    expect(consumption).toHaveTextContent(
      'USD equivalent $2.62 · tokens: 6,500 · comparison value $2.50 · CPU 1 min 30 s core time · memory peak 4.0 KiB',
    );
    expect(consumption.textContent).not.toMatch(/runtime/);
    expect(within(summary).queryByTestId('task.details.charges')).toBeNull();
    expect(await screen.findByTestId('glance.cost.link')).toHaveTextContent('$1.23');
    expect(screen.getAllByText('$1.23')).toHaveLength(1);
    expect(screen.getAllByText(/^Runtime$/)).toHaveLength(1);
    expect(screen.getAllByText(/^Cost so far$/)).toHaveLength(1);
    expect(within(summary).queryByTestId('task.details.number')).toBeNull();
    expect(within(summary).queryByTestId('task.details.agent')).toBeNull();
  });
});

describe('German', () => {
  it('speaks German', async () => {
    await glancePage({
      locale: 'de',
      glance: (_w, row) => ({ ...fixture('pulls'), task: row, state: 'waiting' }),
    });
    await shown();
    expect(screen.getByTestId('glance.state.word')).toHaveTextContent('Wartet');
    expect(screen.getByTestId('glance.pulls.count')).toHaveTextContent('3 Pull Requests');
    expect(screen.getAllByTestId('glance.stage.via')[0]).toHaveTextContent('hineingemergt');
    expect(screen.getAllByTestId('glance.stage.reason')[0]).toHaveTextContent(
      'die Plattform kann die Branches des Repositorys noch nicht lesen',
    );
    for (const id of ['glance.state', 'glance.pulls']) expect(screen.getByTestId(id).textContent).not.toMatch(/ß/);
  });
});
