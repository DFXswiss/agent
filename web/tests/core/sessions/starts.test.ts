// U-WEB-core-starts (ADR-715): who started whom without React - the read with the hub's totals and its checks, the
// pin, when the live channel asks for a new read, the tree over several levels with its creators (a person, an agent,
// an orchestrator session inside and outside the tree, none, a cycle), its rows, the groups of a creator's tasks by
// their state with what is open at first and what a head and a group count, and the short ID and model of a node.
// The page shows the hub's read as it is (owner rule 2026-12-10): no live session is merged, nothing is counted here.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  cardOpenAtFirst,
  changedSince,
  flattenStarts,
  fromEntry,
  GROUP_OF_STATE,
  groupKey,
  groupOf,
  groupsOpenAtFirst,
  groupTasks,
  isStartSession,
  loadStarts,
  modelFamily,
  modelLabel,
  setPin,
  shortId,
  START_GROUPS,
  type StartLine,
  startLines,
  type StartNode,
  type StartSession,
  type Starts,
  startTree,
} from '../../../src/core/sessions/starts';
import { type AttentionRow, putAttentionRows, WORK_STATES } from '../../../src/core/store/slices/attention';
import { workStateIn } from '../../../src/core/tasks/workStates';

/** An attention record as the hub sends it (`attention_row`). */
const RECORD: AttentionRow = {
  task_id: 't1',
  category: 'working',
  reason: 'working',
  ref_kind: null,
  ref_id: null,
  since: '2026-11-21T12:00:00.000Z',
  seq: 1,
  subagents_total: 0,
  subagents_active: 0,
  updated_at: '2026-11-21T12:00:00.000Z',
  agent_state: 'working',
  since_kind: 'working',
  overview: 'working',
  situation: 'working',
  work_state: 'working',
  next_action: null,
  waits_for: null,
};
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

describe('the groups of a creator', () => {
  // six tasks of one person, in the read's order (T5 pinned first), each with its main session; their states as the
  // ring and word of each row show them
  const task = (n: number): string => `0190f000-0000-7000-8000-0000000002${n.toString().padStart(2, '0')}`;
  const STATES: Readonly<Record<string, string | null>> = {
    [task(5)]: 'done',
    [task(1)]: 'working',
    [task(2)]: 'merge',
    [task(3)]: 'noagent',
    [task(4)]: 'waiting',
    [task(6)]: 'merge',
  };
  const ORDER = [5, 1, 2, 3, 4, 6];
  const stateOf = (taskId: string): string | null => STATES[taskId] ?? null;
  const read = (overrides: Partial<Starts> = {}) =>
    starts({
      tasks: ORDER.map((n) => ({
        task: row(task(n)),
        pinned_at: n === 5 ? at(50) : null,
        creator: { kind: 'user' as const, id: PERSON, session: null },
      })),
      sessions: ORDER.map((n) => session(30 + n, task(n), null)),
      ...overrides,
    });
  const taskOf = (node: StartNode): string => (node.kind === 'session' ? node.task!.task.task_id : node.key);
  /** The lines as [kind, key or group, open] (a group: its group and count). */
  const shape = (lines: readonly StartLine[]) =>
    lines.map((line) =>
      line.kind === 'group' ? ['group', line.group, line.count, line.open] : ['node', line.row.node.key, line.open],
    );

  it('assigns every task state the hub names to exactly one group, explicitly', () => {
    expect(Object.keys(GROUP_OF_STATE).sort()).toEqual([...WORK_STATES].sort());
    expect(GROUP_OF_STATE).toEqual({
      merge: 'waiting',
      waiting: 'waiting',
      working: 'running',
      noagent: 'notstarted',
      done: 'finished',
    });
    for (const state of WORK_STATES) expect(groupOf(state)).toBe(GROUP_OF_STATE[state]);
    expect(START_GROUPS).toEqual(['waiting', 'running', 'notstarted', 'finished']);
  });

  it('puts a task without a known state, or with a state this client does not know, into no group', () => {
    expect(groupOf(null)).toBeNull();
    expect(groupOf('blocked')).toBeNull();
    // a name of the object's prototype is no state either
    expect(groupOf('toString')).toBeNull();
    expect(groupOf('')).toBeNull();
  });

  it('groups no task of a creator while one of them has no known state', () => {
    const children = startTree(read())[0]!.children;
    for (const unknown of [null, 'blocked']) {
      expect(groupTasks(children, (id) => (id === task(6) ? unknown : stateOf(id)))).toBeNull();
    }
    // a node without a task (a subagent) has no state either
    const subagent = startTree(starts())[0]!.children[0]!.children[0]!;
    expect(groupTasks([subagent], () => 'done')).toBeNull();
  });

  it('lists the tasks of a creator with a task of unknown state as one list, the head naming only how many', () => {
    const tree = startTree(
      read({ sessions: [...ORDER.map((n) => session(30 + n, task(n), null)), session(40, task(1), 31)] }),
    );
    const unknown = (id: string) => (id === task(3) ? null : stateOf(id));
    const lines = startLines(tree, unknown, PERSON, false, (key, atFirst) => (key === id(31) ? true : atFirst));
    // as before the groups: the head, the tasks in the read's order, a task's subtree as far as it is open
    expect(shape(lines)).toEqual([
      ['node', `user:${PERSON}`, true],
      ...ORDER.flatMap((n) => [['node', id(30 + n), true], ...(n === 1 ? [['node', id(40), true]] : [])]),
    ]);
    expect(lines[0]).toMatchObject({ counts: { tasks: 6, states: null } });
    expect(lines.filter((line) => line.kind === 'node').map((line) => line.row.depth)).toEqual([
      0, 1, 1, 2, 1, 1, 1, 1,
    ]);
    // the state becomes known (the live channel): the groups come
    const known = startLines(tree, stateOf, PERSON, false, (_key, atFirst) => atFirst);
    expect(known.some((line) => line.kind === 'group')).toBe(true);
    // a cut read counts nothing, grouped or not
    expect(startLines(tree, unknown, PERSON, true, (_key, atFirst) => atFirst)[0]).toMatchObject({ counts: null });
  });

  it('keeps the order of the read within a group and leaves out a group without a task', () => {
    const groups = groupTasks(startTree(read())[0]!.children, stateOf)!;
    expect(groups.map((item) => [item.group, item.nodes.map(taskOf)])).toEqual([
      // the waiting tasks in the read's order: merge (T2), waiting (T4), merge (T6)
      ['waiting', [task(2), task(4), task(6)]],
      ['running', [task(1)]],
      ['notstarted', [task(3)]],
      // the pinned task stays first of its group
      ['finished', [task(5)]],
    ]);
    // only finished and waiting tasks: no group "Running" or "Not started"
    const fewer = groupTasks(startTree(read())[0]!.children, (id) => (id === task(5) ? 'done' : 'waiting'));
    expect(fewer!.map((item) => item.group)).toEqual(['waiting', 'finished']);
    expect(groupTasks([], stateOf)).toEqual([]);
    // a pin moves a task to the top of its group: the read lists T4 first now
    const pinned = read({
      tasks: [4, 5, 1, 2, 3, 6].map((n) => ({
        task: row(task(n)),
        pinned_at: n === 4 ? at(60) : null,
        creator: { kind: 'user' as const, id: PERSON, session: null },
      })),
    });
    expect(groupTasks(startTree(pinned)[0]!.children, stateOf)![0]!.nodes.map(taskOf)).toEqual([
      task(4),
      task(2),
      task(6),
    ]);
  });

  it('opens "Waiting" and "Running" at first, else the first group there is', () => {
    expect([...groupsOpenAtFirst(['waiting', 'running', 'notstarted', 'finished'])]).toEqual(['waiting', 'running']);
    expect([...groupsOpenAtFirst(['running', 'finished'])]).toEqual(['running']);
    expect([...groupsOpenAtFirst(['waiting', 'notstarted'])]).toEqual(['waiting']);
    expect([...groupsOpenAtFirst(['notstarted', 'finished'])]).toEqual(['notstarted']);
    expect([...groupsOpenAtFirst(['finished'])]).toEqual(['finished']);
    expect([...groupsOpenAtFirst([])]).toEqual([]);
  });

  it("opens the signed-in person's own card at first, else the first card", () => {
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: null } },
          { task: row(T1), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
        ],
        sessions: [session(1, T1, null), session(2, T2, null)],
      }),
    );
    expect(cardOpenAtFirst(tree, PERSON)).toBe(`user:${PERSON}`);
    // an agent with the person's ID is not the person's own card
    expect(cardOpenAtFirst(tree, AGENT)).toBe(`agent:${AGENT}`);
    expect(cardOpenAtFirst(tree, 'someone else')).toBe(`agent:${AGENT}`);
    expect(cardOpenAtFirst(tree, null)).toBe(`agent:${AGENT}`);
    expect(cardOpenAtFirst([], PERSON)).toBeNull();
  });

  it('lists the head with its counts, the groups and the tasks of the open groups', () => {
    const tree = startTree(read());
    const lines = startLines(tree, stateOf, PERSON, false, (_key, atFirst) => atFirst);
    expect(shape(lines)).toEqual([
      ['node', `user:${PERSON}`, true],
      ['group', 'waiting', 3, true],
      ['node', id(32), true],
      ['node', id(34), true],
      ['node', id(36), true],
      ['group', 'running', 1, true],
      ['node', id(31), true],
      ['group', 'notstarted', 1, false],
      ['group', 'finished', 1, false],
    ]);
    expect(lines[0]).toMatchObject({ counts: { tasks: 6, states: { waiting: 3, running: 1 } } });
    // the tasks keep their depth below the creator; a group knows its card and its place there
    expect(lines.filter((line) => line.kind === 'node').map((line) => line.row.depth)).toEqual([0, 1, 1, 1, 1]);
    expect(lines.filter((line) => line.kind === 'group').map((line) => [line.key, line.card, line.index])).toEqual(
      START_GROUPS.map((group, index) => [groupKey(`user:${PERSON}`, group), `user:${PERSON}`, index]),
    );
    expect(lines.every((line) => line.kind === 'group' || line.row.depth === 0 || line.counts === null)).toBe(true);
  });

  it('opens the first group there is when a creator has neither waiting nor running tasks', () => {
    const lines = startLines(
      startTree(read()),
      (id) => (id === task(5) ? 'done' : 'noagent'),
      PERSON,
      false,
      (_k, a) => a,
    );
    expect(shape(lines)).toEqual([
      ['node', `user:${PERSON}`, true],
      ['group', 'notstarted', 5, true],
      ...[1, 2, 3, 4, 6].map((n) => ['node', id(30 + n), true]),
      ['group', 'finished', 1, false],
    ]);
    expect(lines[0]).toMatchObject({ counts: { tasks: 6, states: { waiting: 0, running: 0 } } });
  });

  it("follows the person's choices: a card or group closed or opened, a task's subagents shown", () => {
    const tree = startTree(
      read({
        sessions: [...ORDER.map((n) => session(30 + n, task(n), null)), session(40, task(1), 31)],
      }),
    );
    const choices = new Map<string, boolean>([
      [groupKey(`user:${PERSON}`, 'waiting'), false],
      [groupKey(`user:${PERSON}`, 'finished'), true],
      [id(31), true],
    ]);
    const lines = startLines(tree, stateOf, PERSON, false, (key, atFirst) => choices.get(key) ?? atFirst);
    expect(shape(lines)).toEqual([
      ['node', `user:${PERSON}`, true],
      ['group', 'waiting', 3, false],
      ['group', 'running', 1, true],
      ['node', id(31), true],
      ['node', id(40), true],
      ['group', 'notstarted', 1, false],
      ['group', 'finished', 1, true],
      ['node', id(35), true],
    ]);
    // the subagent keeps its depth below its task
    expect(lines.find((line) => line.kind === 'node' && line.row.node.key === id(40))).toMatchObject({
      row: { depth: 2 },
    });
    // a closed card shows its head alone, with its counts
    const closed = startLines(tree, stateOf, PERSON, false, (key, atFirst) => key !== `user:${PERSON}` && atFirst);
    expect(shape(closed)).toEqual([['node', `user:${PERSON}`, false]]);
    expect(closed[0]).toMatchObject({ counts: { tasks: 6, states: { waiting: 3, running: 1 } } });
    // without an own card the first card is open at first
    const atFirst = (_key: string, open: boolean) => open;
    expect(shape(startLines(tree, stateOf, 'someone else', false, atFirst))).toEqual(
      shape(startLines(tree, stateOf, PERSON, false, atFirst)),
    );
  });

  it("opens only the person's own card at first, the other cards closed", () => {
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: null } },
          { task: row(T1), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null } },
        ],
        sessions: [session(1, T1, null), session(2, T2, null)],
      }),
    );
    const lines = startLines(
      tree,
      () => 'working',
      PERSON,
      false,
      (_key, atFirst) => atFirst,
    );
    expect(shape(lines)).toEqual([
      ['node', `agent:${AGENT}`, false],
      ['node', `user:${PERSON}`, true],
      ['group', 'running', 1, true],
      ['node', id(1), true],
    ]);
  });

  it('counts nothing in a cut read: neither the head nor a group (rule E-58)', () => {
    for (const cut of [read({ more: 4 }), read({ sessionsCut: true })]) {
      const lines = startLines(startTree(cut), stateOf, PERSON, true, (_key, atFirst) => atFirst);
      expect(lines[0]).toMatchObject({ kind: 'node', counts: null });
      expect(lines.filter((line) => line.kind === 'group').map((line) => line.count)).toEqual([null, null, null, null]);
    }
  });

  it('gives a creator without a session of its tasks a card of its head alone', () => {
    const tree = startTree(starts({ sessions: [] }));
    const lines = startLines(tree, stateOf, PERSON, false, (_key, atFirst) => atFirst);
    expect(shape(lines)).toEqual([['node', `user:${PERSON}`, true]]);
    expect(lines[0]).toMatchObject({ counts: { tasks: 0, states: { waiting: 0, running: 0 } } });
  });

  it('groups the tasks below an orchestrator at the top like those below a person', () => {
    const orchestrator = session(20, T3, null, FABLE, 0);
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T1), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: orchestrator } },
          { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: orchestrator } },
        ],
        sessions: [session(1, T1, null), session(2, T2, null)],
      }),
    );
    const lines = startLines(
      tree,
      (id) => (id === T2 ? 'working' : 'done'),
      PERSON,
      false,
      (_key, atFirst) => atFirst,
    );
    expect(shape(lines)).toEqual([
      ['node', `session:${id(20)}`, true],
      ['group', 'running', 1, true],
      ['node', id(2), true],
      ['group', 'finished', 1, false],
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

  it('puts the attention record each task row brings into the store, as a task list does', async () => {
    const t = await taskWorld();
    const record = (task: string, state: string, updated: number): AttentionRow =>
      ({ ...RECORD, task_id: task, work_state: state, updated_at: at(updated) }) as AttentionRow;
    // a newer record of T2 is in the store already (the live channel): the read's older one does not replace it
    putAttentionRows(t.store, t.org, [record(T2, 'done', 90)]);
    const body = {
      generated_at: at(100),
      tasks: [
        {
          task: { ...taskRow(t, { task_id: T1 }), attention: record(T1, 'working', 80) },
          pinned_at: null,
          creator: null,
        },
        {
          task: { ...taskRow(t, { task_id: T2 }), attention: record(T2, 'waiting', 80) },
          pinned_at: null,
          creator: null,
        },
        // no record yet, and one from an older hub without the field
        { task: { ...taskRow(t, { task_id: T3 }), attention: null }, pinned_at: null, creator: null },
        { task: taskRow(t, { task_id: id(104) }), pinned_at: null, creator: null },
        // a record of another task is not this task's
        {
          task: { ...taskRow(t, { task_id: id(105) }), attention: record(T1, 'done', 99) },
          pinned_at: null,
          creator: null,
        },
      ],
      more: 0,
      sessions: [],
      sessions_cut: false,
      totals: { sessions: 0, models: [] },
    };
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => body);
    const read = await loadStarts(t.context, t.org);
    const state = t.store.getState();
    expect(workStateIn(state.attention.rows, T1)).toBe('working');
    expect(workStateIn(state.attention.rows, T2)).toBe('done');
    expect(workStateIn(state.attention.rows, T3)).toBeNull();
    expect(workStateIn(state.attention.rows, id(104))).toBeNull();
    expect(workStateIn(state.attention.rows, id(105))).toBeNull();
    expect(state.attention.orgs[T1]).toBe(t.org);
    // the rows of the read and of the store carry no record (as the rows of a task list)
    expect(read.tasks.every((item) => !('attention' in item.task))).toBe(true);
    expect('attention' in state.tasks.tasks[T1]!).toBe(false);
  });

  it('returns the read but puts no task row into the store when the answer comes after a sign-out', async () => {
    const t = await taskWorld();
    const task = { ...taskRow(t, { task_id: T1 }), attention: { ...RECORD, task_id: T1 } };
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
    // nor a record, and the read's row comes without it
    expect(t.store.getState().attention.rows).toEqual({});
    expect('attention' in read.tasks[0]!.task).toBe(false);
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
