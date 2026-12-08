// U-WEB-core-starts (ADR-715): who started whom without React - the read and its checks, the pin, the sessions the
// live channel adds, the tree over several levels with its creators (a person, an agent, an orchestrator session
// inside and outside the tree, none, a cycle), its rows, totals and time, and the short ID and model of a node.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  dataTime,
  flattenStarts,
  fromEntry,
  isStartSession,
  liveSessions,
  loadStarts,
  modelFamily,
  modelLabel,
  setPin,
  shortId,
  type StartNode,
  type StartSession,
  type Starts,
  startTotals,
  startTree,
  unknownTask,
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
    expect(startTotals(rows)).toEqual({
      sessions: 5,
      models: [
        { model: OPUS, count: 4 },
        { model: FABLE, count: 1 },
      ],
    });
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
    expect(startTotals(flattenStarts(outside)).sessions).toBe(2);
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

  it('adds the sessions of the live channel and ignores a child of an unknown parent', () => {
    const live = [session(6, T1, 4, FABLE, 120), session(7, T1, 99)];
    const rows = flattenStarts(startTree(starts(), live));
    expect(rows.map((item) => item.node.key)).toContain(id(6));
    expect(rows.find((item) => item.node.key === id(6))!.depth).toBe(5);
    expect(rows.map((item) => item.node.key)).not.toContain(id(7));
    expect(dataTime(starts(), live)).toBe(Date.parse(at(120)));
    expect(dataTime(starts(), [])).toBe(Date.parse(at(100)));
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
    const counts = startTotals(
      flattenStarts(
        startTree(starts({ sessions: [session(1, T1, null, null), session(2, T1, 1, 'b'), session(3, T1, 1, 'a')] })),
      ),
    );
    expect(counts.models).toEqual([
      { model: null, count: 1 },
      { model: 'a', count: 1 },
      { model: 'b', count: 1 },
    ]);
  });
});

describe('the live channel', () => {
  const entry = (overrides: Record<string, unknown>): SessionEntry =>
    ({
      row: sessionRow({ org: ORG, wg: WG, me: { id: PERSON } as never }, overrides),
      transitions: [],
      estimatedAt: null,
    }) as never;

  it('brings the new sessions of the listed tasks and tells a session of an unlisted task', () => {
    const read = starts();
    const sessions = {
      known: entry({ session_id: id(1), task_id: T1 }),
      child: entry({ session_id: id(9), task_id: T1, parent_session_id: id(1), model_id: FABLE, created_at: at(130) }),
      broken: entry({ session_id: id(10), task_id: T1, created_at: 'yesterday' }),
      other: entry({ session_id: id(11), task_id: T2, created_at: at(90) }),
    };
    expect(liveSessions(read, sessions)).toEqual([session(9, T1, 1, FABLE, 130)]);
    // a listed session whose model changed since the read: the live row replaces the read's (badge and totals)
    const switched = {
      ...sessions,
      switched: entry({ session_id: id(2), task_id: T1, parent_session_id: id(1), model_id: FABLE, created_at: at(2) }),
    };
    expect(liveSessions(read, switched)).toEqual([session(9, T1, 1, FABLE, 130), session(2, T1, 1, FABLE)]);
    const rows = flattenStarts(startTree(read, liveSessions(read, switched)));
    expect(rows.filter((item) => item.node.key === id(2))).toHaveLength(1);
    expect(startTotals(rows).models).toEqual([
      { model: FABLE, count: 3 },
      { model: OPUS, count: 3 },
    ]);
    expect(fromEntry(entry({ session_id: id(12), parent_session_id: 5 }))).toMatchObject({ parent_session_id: null });
    // T2's session was in the store when the read was sent: it was not listed on purpose (closed long ago, or beyond
    // the limit), whatever its time says
    expect(unknownTask(read, ORG, sessions)).toBe(false);
    const late = { other: entry({ session_id: id(11), task_id: T2, created_at: at(140) }) };
    expect(unknownTask(read, ORG, late)).toBe(false);
    const fresh = { ...sessions, fresh: entry({ session_id: id(13), task_id: T2, created_at: at(140) }) };
    expect(unknownTask(read, ORG, fresh)).toBe(true);
    expect(unknownTask(read, WG, fresh)).toBe(false); // another organization
    // a session that reached the store after the read was sent counts also when it started before `generated_at`
    // (committed just after the read's snapshot)
    expect(unknownTask(read, ORG, { racing: entry({ session_id: id(14), task_id: T2, created_at: at(99) }) })).toBe(
      true,
    );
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
      seen: new Set([id(7)]),
    });
    expect(t.store.getState().tasks.tasks[T1]).toBeDefined();
    expect(t.store.getState().tasks.tasks[T2]).toBeUndefined();
  });

  it('refuses an answer outside the contract', async () => {
    const t = await taskWorld();
    const valid = {
      generated_at: at(1),
      tasks: [],
      more: 0,
      sessions: [],
      sessions_cut: false,
    };
    const broken: unknown[] = [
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
