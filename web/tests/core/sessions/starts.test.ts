// U-WEB-core-starts (ADR-715): who started whom without React - the read with the hub's totals and its checks, the
// pin, when the live channel asks for a new read, the tree over several levels with its creators (a person, an agent,
// an orchestrator session inside and outside the tree, none, a cycle), its rows, and the short ID and model of a node.
// The page shows the hub's read as it is (owner rule 2026-12-10): no live session is merged, nothing is counted here.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  changedSince,
  flattenStarts,
  fromEntry,
  isStartSession,
  loadStarts,
  modelFamily,
  modelLabel,
  setPin,
  shortId,
  type StartNode,
  type StartSession,
  type Starts,
  startTree,
} from '../../../src/core/sessions/starts';
import { putSession, type SessionEntry, type SessionRow, type TaskRow } from '../../../src/core/store/slices/tasks';
import { sessionRow, taskRow, taskWorld } from '../tasks/world';

const ORG = '0190f000-0000-7000-8000-00000000000a';
const WG = '0190f000-0000-7000-8000-00000000000b';
const PERSON = '0190f000-0000-7000-8000-0000000000c1';
const AGENT = '0190f000-0000-7000-8000-0000000000c2';
const T1 = '0190f000-0000-7000-8000-000000000101';
const T2 = '0190f000-0000-7000-8000-000000000102';
const T3 = '0190f000-0000-7000-8000-000000000103';
const FABLE = 'claude-fable-5-2';
const OPUS = 'claude-opus-5-5';

const at = (second: number): string => new Date(Date.UTC(2026, 10, 21, 12, 0, second)).toISOString();
const id = (n: number): string => `0190f000-0000-7000-8000-${n.toString(16).padStart(12, '0')}`;

const session = (
  n: number,
  task: string,
  parent: number | null,
  model: string | null = OPUS,
  second = n,
): StartSession => ({
  session_id: id(n),
  task_id: task,
  parent_session_id: parent === null ? null : id(parent),
  model_id: model,
  created_at: at(second),
});

const row = (task: string, overrides: Partial<TaskRow> = {}): TaskRow =>
  taskRow({ org: ORG, wg: WG, me: { id: PERSON } as never }, { task_id: task, ...overrides }) as TaskRow;

function starts(overrides: Partial<Starts> = {}): Starts {
  return {
    generatedAt: at(100),
    tasks: [
      { task: row(T1, { number: 7 } as never), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
    ],
    more: 0,
    sessions: [session(1, T1, null, FABLE), session(2, T1, 1), session(3, T1, 2), session(4, T1, 3), session(5, T1, 1)],
    sessionsCut: false,
    totals: { sessions: 5, models: [] },
    // the session of T2 was in the store when the read was sent
    seen: new Set([id(11)]),
    ...overrides,
  };
}

const keys = (nodes: readonly StartNode[]): string[] => flattenStarts(nodes).map((item) => item.node.key);

describe('the tree', () => {
  it('nests the subagents below their parents over three levels, oldest first, below the task creator', () => {
    const tree = startTree(starts());
    expect(tree).toHaveLength(1);
    const top = tree[0]!;
    expect(top).toMatchObject({ kind: 'origin', key: `user:${PERSON}`, origin: { kind: 'user', id: PERSON } });
    const main = top.children[0]!;
    expect(main).toMatchObject({ kind: 'session', key: id(1) });
    expect(main.kind === 'session' && main.task?.task.task_id).toBe(T1);
    expect(main.children.map((child) => child.key)).toEqual([id(2), id(5)]);
    const rows = flattenStarts(tree);
    expect(rows.map((item) => [item.node.key, item.depth])).toEqual([
      [`user:${PERSON}`, 0],
      [id(1), 1],
      [id(2), 2],
      [id(3), 3],
      [id(4), 4],
      [id(5), 2],
    ]);
  });

  it('puts the tasks an orchestrator created below it: inside the tree, at the top, or as a group of their own', () => {
    const orchestrator = session(20, T3, null, FABLE, 0);
    const read = starts({
      tasks: [
        { task: row(T1), pinned_at: at(50), creator: { kind: 'agent', id: AGENT, session: orchestrator } },
        { task: row(T3), pinned_at: null, creator: null },
        { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: null } },
      ],
      sessions: [orchestrator, session(1, T1, null), session(2, T2, null, null), session(21, T3, 20)],
    });
    // T3's main session is the orchestrator: T1 hangs below it, after its own subagent
    const tree = startTree(read);
    expect(tree.map((node) => node.key)).toEqual(['unknown', `agent:${AGENT}`]);
    expect(keys(tree)).toEqual(['unknown', id(20), id(21), id(1), `agent:${AGENT}`, id(2)]);
    const counted = flattenStarts(tree).find((item) => item.node.key === id(20))!;
    expect(counted.node.children).toHaveLength(2);
    // without the orchestrator's own task it is a node at the top
    const outside = startTree({ ...read, tasks: read.tasks.slice(0, 1), sessions: [session(1, T1, null)] });
    expect(outside).toEqual([
      {
        kind: 'session',
        key: `session:${id(20)}`,
        session: orchestrator,
        task: null,
        role: 'orchestrator',
        children: [expect.objectContaining({ key: id(1), role: null })],
      },
    ]);
    // the session that asked a person with `person.request` (the hub names that person, `user`)
    const asked = startTree({
      ...read,
      tasks: [{ ...read.tasks[0]!, creator: { kind: 'user', id: PERSON, session: orchestrator } }],
      sessions: [session(1, T1, null)],
    });
    expect(asked[0]).toMatchObject({ kind: 'session', key: `session:${id(20)}`, role: 'asking' });
  });

  it('puts first the top node that holds the pinned task, also below an orchestrator', () => {
    const orchestrator = session(20, T3, null, FABLE, 0);
    const tree = startTree(
      starts({
        tasks: [
          // pinned, created by the orchestrator that is T3's main session; T3 itself comes last
          { task: row(T2), pinned_at: at(50), creator: { kind: 'agent', id: AGENT, session: orchestrator } },
          { task: row(T1), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
          { task: row(T3), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: null } },
        ],
        sessions: [orchestrator, session(1, T1, null), session(2, T2, null)],
      }),
    );
    expect(tree.map((node) => node.key)).toEqual([`agent:${AGENT}`, `user:${PERSON}`]);
    expect(keys(tree)).toEqual([`agent:${AGENT}`, id(20), id(2), `user:${PERSON}`, id(1)]);
    // top nodes without any session keep their order at the end
    const empty = startTree(
      starts({
        tasks: [
          { task: row(T1), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
          { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: null } },
          { task: row(T3), pinned_at: null, creator: null },
        ],
        sessions: [session(3, T3, null)],
      }),
    );
    expect(empty.map((node) => node.key)).toEqual(['unknown', `user:${PERSON}`, `agent:${AGENT}`]);
  });

  it('keeps every task of a cycle of creators', () => {
    const one = session(1, T1, null);
    const two = session(2, T2, null);
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T1), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: two } },
          { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: PERSON, session: one } },
        ],
        sessions: [one, two],
      }),
    );
    // neither orchestrator is reached from a top node: the first becomes one, and the second hangs below it once
    expect(tree.map((node) => node.kind)).toEqual(['origin']);
    expect(keys(tree)).toEqual([`session:${id(2)}`, id(1), id(2)]);
  });

  it('groups the tasks of one creator, keeps a task without sessions and orders sessions of one millisecond by ID', () => {
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T1), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
          { task: row(T2), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
          { task: row(T3), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
        ],
        sessions: [session(9, T2, null, OPUS, 1), session(1, T1, null, OPUS, 1)],
      }),
    );
    // T3 has no session (the read cut them): nothing to show for it
    expect(keys(tree)).toEqual([`user:${PERSON}`, id(1), id(9)]);
  });

  it('ignores a child of an unknown parent', () => {
    const rows = flattenStarts(startTree(starts({ sessions: [...starts().sessions, session(7, T1, 99)] })));
    expect(rows.map((item) => item.node.key)).not.toContain(id(7));
  });

  it('shows the short ID and the model of a node', () => {
    expect(shortId('0193000a-1b2c-7000-8000-000000000001')).toBe('0193000a-1b2c');
    expect(modelFamily(FABLE)).toBe('fable');
    expect(modelFamily(OPUS)).toBe('opus');
    expect(modelFamily('claude-sonnet-5-5')).toBe('sonnet');
    expect(modelFamily('claude-haiku-5-5')).toBe('haiku');
    expect(modelFamily('claude-other-1-0')).toBe('other');
    expect(modelFamily('gpt-5')).toBe('other');
    expect(modelFamily(null)).toBe('other');
    expect(modelLabel(FABLE)).toBe('Fable 5.2');
    expect(modelLabel(null)).toBeNull();
  });
});

describe('the live channel', () => {
  const entry = (overrides: Record<string, unknown>): SessionEntry =>
    ({
      row: sessionRow({ org: ORG, wg: WG, me: { id: PERSON } as never }, overrides),
      transitions: [],
      estimatedAt: null,
    }) as never;

  it('asks for a new read for a session the read does not show or a changed model, never merges one', () => {
    const read = starts();
    const known = {
      known: entry({ session_id: id(1), task_id: T1, model_id: FABLE }),
      // T2's session was in the store when the read was sent: not listed on purpose (closed long ago, or beyond the
      // limit), whatever its time says
      other: entry({ session_id: id(11), task_id: T2, created_at: at(140) }),
      // a listed session whose model the live channel does not name
      nameless: entry({ session_id: id(2), task_id: T1, model_id: null }),
    };
    expect(changedSince(read, ORG, known)).toBe(false);
    // a new session of a listed task
    const child = entry({ session_id: id(9), task_id: T1, parent_session_id: id(1), created_at: at(130) });
    expect(changedSince(read, ORG, { ...known, child })).toBe(true);
    // a listed session whose model changed since the read
    const switched = entry({ session_id: id(2), task_id: T1, model_id: FABLE });
    expect(changedSince(read, ORG, { ...known, nameless: switched })).toBe(true);
    // a session of a task the read did not list that reached the store after the read was sent, also when it started
    // before `generated_at` (committed just after the read's snapshot)
    const fresh = entry({ session_id: id(14), task_id: T2, created_at: at(99) });
    expect(changedSince(read, ORG, { ...known, fresh })).toBe(true);
    expect(changedSince(read, WG, { ...known, fresh })).toBe(false); // another organization
    // the tree is the read's alone: a live session never joins it
    expect(keys(startTree(read))).not.toContain(id(9));
    expect(fromEntry(entry({ session_id: id(12), parent_session_id: 5 }))).toMatchObject({ parent_session_id: null });
  });
});

describe('the read', () => {
  it('reads the tree in one request and puts the task rows into the store', async () => {
    const t = await taskWorld();
    const task = taskRow(t, { task_id: T1 });
    const foreign = taskRow({ ...t, org: ORG }, { task_id: T2 });
    const body = {
      generated_at: at(100),
      tasks: [
        { task, pinned_at: at(50), creator: { kind: 'user', id: t.me.id, session: null } },
        { task: foreign, pinned_at: null, creator: null },
      ],
      more: 3,
      sessions: [session(1, T1, null), session(2, T2, null)],
      sessions_cut: true,
      // the hub's figures over every session of the listed tasks, also the cut ones: shown as they are
      totals: {
        sessions: 7,
        models: [
          { model: OPUS, count: 6 },
          { model: null, count: 1 },
        ],
      },
    };
    // a session in the store before the read is sent, and one that arrives while it runs
    putSession(t.store, sessionRow(t, { session_id: id(7), task_id: T1 }) as SessionRow, [], t.clock.now);
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => {
      putSession(t.store, sessionRow(t, { session_id: id(8), task_id: T1 }) as SessionRow, [], t.clock.now);
      return body;
    });
    const read = await loadStarts(t.context, t.org);
    expect(t.client.calls.map((call) => call.target)).toEqual([`/v1/orgs/${t.org}/session-starts`]);
    expect(read).toEqual({
      generatedAt: at(100),
      tasks: [body.tasks[0]],
      more: 3,
      sessions: [session(1, T1, null)],
      sessionsCut: true,
      totals: body.totals,
      seen: new Set([id(7)]),
    });
    expect(t.store.getState().tasks.tasks[T1]).toBeDefined();
    expect(t.store.getState().tasks.tasks[T2]).toBeUndefined();
  });

  it('returns the read but puts no task row into the store when the answer comes after a sign-out', async () => {
    const t = await taskWorld();
    const task = taskRow(t, { task_id: T1 });
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => {
      // a sign-out while the tree is read
      t.store.reset();
      return {
        generated_at: at(100),
        tasks: [{ task, pinned_at: null, creator: null }],
        more: 0,
        sessions: [session(1, T1, null)],
        sessions_cut: false,
        totals: { sessions: 1, models: [] },
      };
    });
    const read = await loadStarts(t.context, t.org);
    expect(read.tasks.map((item) => item.task.task_id)).toEqual([T1]);
    expect(read.sessions).toEqual([session(1, T1, null)]);
    expect(t.store.getState().tasks.tasks).toEqual({});
  });

  it('refuses an answer outside the contract', async () => {
    const t = await taskWorld();
    const valid = {
      generated_at: at(1),
      tasks: [],
      more: 0,
      sessions: [],
      sessions_cut: false,
      totals: { sessions: 0, models: [] },
    };
    const broken: unknown[] = [
      { ...valid, totals: undefined },
      { ...valid, totals: { sessions: -1, models: [] } },
      { ...valid, totals: { sessions: 1, models: [{ model: 3, count: 1 }] } },
      { ...valid, totals: { sessions: 1, models: [{ model: null, count: 0 }] } },
      { ...valid, totals: { sessions: 1, models: 'x' } },
      null,
      { ...valid, generated_at: 'soon' },
      { ...valid, generated_at: 5 },
      { ...valid, generated_at: '' },
      { ...valid, tasks: {} },
      { ...valid, tasks: [{ task: {}, pinned_at: null, creator: null }] },
      { ...valid, tasks: [{ task: taskRow(t), pinned_at: 'x', creator: null }] },
      { ...valid, tasks: [{ task: taskRow(t), pinned_at: null, creator: { kind: 'device', id: 'x', session: null } }] },
      { ...valid, tasks: [{ task: taskRow(t), pinned_at: null, creator: { kind: 'user', id: '', session: null } }] },
      { ...valid, tasks: [{ task: taskRow(t), pinned_at: null, creator: { kind: 'agent', id: 'x', session: {} } }] },
      { ...valid, more: -1 },
      { ...valid, sessions: null },
      { ...valid, sessions: [{ ...session(1, T1, null), model_id: 5 }] },
      { ...valid, sessions_cut: 'no' },
    ];
    for (const body of broken) {
      t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => body);
      await expect(loadStarts(t.context, t.org), JSON.stringify(body)).rejects.toEqual(
        new HubError('unavailable', 200),
      );
    }
    expect(isStartSession({ ...session(1, T1, null), parent_session_id: 3 })).toBe(false);
    expect(isStartSession(session(1, T1, 2))).toBe(true);
  });

  it('pins and unpins a task at the hub', async () => {
    const t = await taskWorld();
    t.client.on(`PUT /v1/tasks/${T1}/pin`, () => ({ task_id: T1, pinned_at: at(5) }));
    t.client.on(`DELETE /v1/tasks/${T1}/pin`, () => ({ task_id: T1, pinned_at: null }));
    await setPin(t.context, T1, true);
    await setPin(t.context, T1, false);
    expect(t.client.calls.map((call) => [call.method, call.target, call.body])).toEqual([
      ['PUT', `/v1/tasks/${T1}/pin`, {}],
      ['DELETE', `/v1/tasks/${T1}/pin`, undefined],
    ]);
  });
});
