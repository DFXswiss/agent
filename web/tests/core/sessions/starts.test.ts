// U-WEB-core-starts (ADR-715): who started whom without React - the read with the hub's totals, each task's state,
// group and record and the hub's figures of each creator's card, its checks, the pin, the one rule of when the page
// reads again (kind of change × state of the last attempt) and its snapshot, the tree over several levels with its creators (a person, an
// agent, an orchestrator session inside and outside the tree, none, a cycle), the groups of a creator's tasks as the hub
// names them with what is open at first, and the short ID and model of a node. The page shows the hub's read as it is
// (owner rule 2026-12-10): no live session or record is merged, nothing is counted here.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  type Attempt,
  type CardCounts,
  cardOpenAtFirst,
  changeSince,
  fromEntry,
  groupKey,
  groupsOpenAtFirst,
  groupTasks,
  isStartSession,
  loadStarts,
  modelLabel,
  readAgain,
  type Sent,
  setPin,
  shortId,
  START_GROUPS,
  type StartGroup,
  type StartLine,
  startLines,
  type StartNode,
  type StartSession,
  type Starts,
  type StartTask,
  sentFrom,
  startTree,
  ungroupedCards,
  versionKey,
} from '../../../src/core/sessions/starts';
import { type AttentionRow, putAttentionRows } from '../../../src/core/store/slices/attention';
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
const record = (task: string, state: string | null, updated: number, seq = 1): AttentionRow =>
  ({ ...RECORD, task_id: task, work_state: state, updated_at: at(updated), seq }) as AttentionRow;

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

/** A task of a read; its state, record and group default to none. */
type TaskIn = Omit<StartTask, 'state' | 'reason' | 'record' | 'recorded' | 'group'> &
  Partial<Pick<StartTask, 'state' | 'reason' | 'record' | 'recorded' | 'group'>>;
const full = (item: TaskIn): StartTask => ({
  state: null,
  reason: null,
  record: null,
  recorded: true,
  group: null,
  ...item,
});

function starts(overrides: Omit<Partial<Starts>, 'tasks'> & { readonly tasks?: readonly TaskIn[] } = {}): Starts {
  const { tasks, ...rest } = overrides;
  return {
    generatedAt: at(100),
    tasks: (
      tasks ?? [
        {
          task: row(T1, { number: 7 } as never),
          pinned_at: null,
          creator: { kind: 'user', id: PERSON, session: null },
        },
      ]
    ).map(full),
    more: 0,
    sessions: [session(1, T1, null, FABLE), session(2, T1, 1), session(3, T1, 2), session(4, T1, 3), session(5, T1, 1)],
    sessionsCut: false,
    totals: { sessions: 5, models: [] },
    creators: null,
    ...rest,
  };
}

/** The nodes depth first as [key, depth]. */
const flat = (nodes: readonly StartNode[], depth = 0): [string, number][] =>
  nodes.flatMap((node): [string, number][] => [[node.key, depth], ...flat(node.children, depth + 1)]);
const keys = (nodes: readonly StartNode[]): string[] => flat(nodes).map(([key]) => key);
const find = (nodes: readonly StartNode[], key: string): StartNode | undefined =>
  nodes.map((node) => (node.key === key ? node : find(node.children, key))).find((node) => node !== undefined);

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
    expect(flat(tree)).toEqual([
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
    expect(find(tree, id(20))!.children).toHaveLength(2);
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
    // neither orchestrator is reached from a top node: each heads a card of its own task, every session once
    expect(tree.map((node) => node.kind)).toEqual(['origin', 'origin']);
    expect(flat(tree)).toEqual([
      [`session:${id(2)}`, 0],
      [id(1), 1],
      [`session:${id(1)}`, 0],
      [id(2), 1],
    ]);
  });

  it("puts each task of a cycle directly into its creator's card, also a third task of the second creator", () => {
    const one = session(1, T1, null);
    const two = session(2, T2, null);
    const three = session(3, T3, null);
    const read = starts({
      tasks: [
        { task: row(T1), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: two } },
        { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: one } },
        { task: row(T3), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: one } },
      ],
      sessions: [one, two, three],
    });
    const tree = startTree(read);
    const ids = keys(tree).filter((key) => !key.startsWith('session:'));
    expect(ids.sort()).toEqual([id(1), id(2), id(3)]);
    // both tasks of the second creator stand in its card, as many as the hub counts for it, none below another card
    expect(flat(tree)).toEqual([
      [`session:${id(2)}`, 0],
      [id(1), 1],
      [`session:${id(1)}`, 0],
      [id(2), 1],
      [id(3), 1],
    ]);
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

  it('places every session of a cycle of two creators once, also a second main session of the first task', () => {
    const one = session(1, T1, null);
    const again = session(2, T1, null);
    const two = session(3, T2, null);
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T1), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: two } },
          { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: one } },
        ],
        sessions: [one, again, two],
      }),
    );
    const ids = keys(tree).filter((key) => !key.startsWith('session:'));
    expect(ids.sort()).toEqual([id(1), id(2), id(3)].sort());
    expect(new Set(keys(tree)).size).toBe(keys(tree).length);
  });

  it('ignores a child of an unknown parent', () => {
    expect(keys(startTree(starts({ sessions: [...starts().sessions, session(7, T1, 99)] })))).not.toContain(id(7));
  });

  it('shows the short ID and the model of a node', () => {
    expect(shortId('0193000a-1b2c-7000-8000-000000000001')).toBe('0193000a-1b2c');
    expect(modelLabel(FABLE)).toBe('Fable 5.2');
    // of every provider by the name the hub gives it; without one a model it cannot name keeps its ID
    expect(modelLabel('model-x-1', 'Model X 1')).toBe('Model X 1');
    expect(modelLabel('model-x-1')).toBe('model-x-1');
    expect(modelLabel(null, 'Model X 1')).toBeNull();
  });
});

describe('the groups of a creator', () => {
  // six tasks of one person, in the read's order (T5 pinned first), each with its main session and the group the hub
  // names for it
  const task = (n: number): string => `0190f000-0000-7000-8000-0000000002${n.toString().padStart(2, '0')}`;
  const GROUPS: Readonly<Record<number, StartGroup | null>> = {
    5: 'finished',
    1: 'running',
    2: 'waiting',
    3: 'noagent',
    4: 'waiting',
    6: 'waiting',
  };
  const ORDER = [5, 1, 2, 3, 4, 6];
  const ME = `user:${PERSON}`;
  /** The hub's figures of the person's card (not the rows below it: a figure the client never counts). */
  const FIGURES: CardCounts = { tasks: 6, groups: { waiting: 3, running: 1, noagent: 1, finished: 1 } };
  const read = (
    groups: Readonly<Record<number, StartGroup | null>> = GROUPS,
    overrides: Omit<Partial<Starts>, 'tasks'> = {},
  ) =>
    starts({
      tasks: ORDER.map((n) => ({
        task: row(task(n)),
        pinned_at: n === 5 ? at(50) : null,
        creator: { kind: 'user' as const, id: PERSON, session: null },
        group: groups[n] ?? null,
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
  const atFirst = (_key: string, open: boolean) => open;

  it('names the groups in the order of the page, with "No agent" for the tasks without a working agent', () => {
    expect(START_GROUPS).toEqual(['waiting', 'running', 'pending', 'unknown', 'noagent', 'finished']);
  });

  it('keeps a task that goes on by itself and an unknown one apart from the tasks at rest', () => {
    const tree = startTree(read({ ...GROUPS, 4: 'pending', 6: 'unknown' }));
    const groups = { waiting: 1, running: 1, pending: 1, unknown: 1, noagent: 1, finished: 1 };
    expect(shape(startLines(tree, new Map([[ME, { tasks: 6, groups }]]), PERSON, atFirst))).toEqual([
      ['node', ME, true],
      ['group', 'waiting', 1, true],
      ['node', id(32), true],
      ['group', 'running', 1, true],
      ['node', id(31), true],
      ['group', 'pending', 1, false],
      ['group', 'unknown', 1, false],
      ['group', 'noagent', 1, false],
      ['group', 'finished', 1, false],
    ]);
  });

  it('keeps the order of the read within a group and leaves out a group without a task', () => {
    const groups = groupTasks(startTree(read())[0]!.children)!;
    expect(groups.map((item) => [item.group, item.nodes.map(taskOf)])).toEqual([
      ['waiting', [task(2), task(4), task(6)]],
      ['running', [task(1)]],
      ['noagent', [task(3)]],
      // the pinned task stays first of its group
      ['finished', [task(5)]],
    ]);
    // only finished and waiting tasks: no group "Running" or "No agent"
    const fewer = groupTasks(startTree(read({ ...GROUPS, 1: 'waiting', 3: 'waiting' }))[0]!.children)!;
    expect(fewer.map((item) => item.group)).toEqual(['waiting', 'finished']);
    expect(groupTasks([])).toEqual([]);
    // a pin moves a task to the top of its group: the read lists T4 first now
    const pinned = starts({
      tasks: [4, 5, 1, 2, 3, 6].map((n) => ({
        task: row(task(n)),
        pinned_at: n === 4 ? at(60) : null,
        creator: { kind: 'user' as const, id: PERSON, session: null },
        group: GROUPS[n]!,
      })),
      sessions: ORDER.map((n) => session(30 + n, task(n), null)),
    });
    expect(groupTasks(startTree(pinned)[0]!.children)![0]!.nodes.map(taskOf)).toEqual([task(4), task(2), task(6)]);
  });

  it('groups no task of a creator while one of them has no group', () => {
    expect(groupTasks(startTree(read({ ...GROUPS, 6: null }))[0]!.children)).toBeNull();
    // a node without a task (a subagent) has no group either
    const subagent = startTree(starts())[0]!.children[0]!.children[0]!;
    expect(groupTasks([subagent])).toBeNull();
  });

  it('keeps both main sessions of a task as rows of its group, the hub naming the task once', () => {
    const twice = read(GROUPS, {
      sessions: [...ORDER.map((n) => session(30 + n, task(n), null)), session(41, task(1), null)],
      creators: new Map([[ME, FIGURES]]),
    });
    const lines = startLines(startTree(twice), twice.creators, PERSON, atFirst);
    expect(shape(lines).slice(5, 8)).toEqual([
      ['group', 'running', 1, true],
      ['node', id(31), true],
      ['node', id(41), true],
    ]);
    expect(lines[0]).toMatchObject({ counts: { tasks: 6 } });
  });

  it('opens "Waiting" and "Running" at first, else the first group there is', () => {
    expect([...groupsOpenAtFirst(['waiting', 'running', 'noagent', 'finished'])]).toEqual(['waiting', 'running']);
    expect([...groupsOpenAtFirst(['running', 'finished'])]).toEqual(['running']);
    expect([...groupsOpenAtFirst(['waiting', 'noagent'])]).toEqual(['waiting']);
    expect([...groupsOpenAtFirst(['noagent', 'finished'])]).toEqual(['noagent']);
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
    expect(cardOpenAtFirst(tree, PERSON)).toBe(ME);
    // an agent with the person's ID is not the person's own card
    expect(cardOpenAtFirst(tree, AGENT)).toBe(`agent:${AGENT}`);
    expect(cardOpenAtFirst(tree, 'someone else')).toBe(`agent:${AGENT}`);
    expect(cardOpenAtFirst(tree, null)).toBe(`agent:${AGENT}`);
    expect(cardOpenAtFirst([], PERSON)).toBeNull();
  });

  it("lists the head with the hub's figures, the groups with theirs and the tasks of the open groups", () => {
    const tree = startTree(read());
    const lines = startLines(tree, new Map([[ME, FIGURES]]), PERSON, atFirst);
    expect(shape(lines)).toEqual([
      ['node', ME, true],
      ['group', 'waiting', 3, true],
      ['node', id(32), true],
      ['node', id(34), true],
      ['node', id(36), true],
      ['group', 'running', 1, true],
      ['node', id(31), true],
      ['group', 'noagent', 1, false],
      ['group', 'finished', 1, false],
    ]);
    expect(lines[0]).toMatchObject({ counts: FIGURES });
    // the tasks keep their depth below the creator; a group knows its card and its place there
    expect(lines.filter((line) => line.kind === 'node').map((line) => line.row.depth)).toEqual([0, 1, 1, 1, 1]);
    expect(lines.filter((line) => line.kind === 'group').map((line) => [line.key, line.card, line.index])).toEqual(
      (['waiting', 'running', 'noagent', 'finished'] as const).map((group, index) => [groupKey(ME, group), ME, index]),
    );
    expect(lines.every((line) => line.kind === 'group' || line.row.depth === 0 || line.counts === null)).toBe(true);
    // the figures are the hub's, whatever the rows below say
    const other: CardCounts = { tasks: 9, groups: { waiting: 4, running: 2, noagent: 2, finished: 1 } };
    const shown = startLines(tree, new Map([[ME, other]]), PERSON, atFirst);
    expect(shown[0]).toMatchObject({ counts: other });
    expect(shown.filter((line) => line.kind === 'group').map((line) => line.count)).toEqual([4, 2, 2, 1]);
  });

  it("shows no figure without the hub's: a cut read, an older hub, a card it does not name, groups it does not count", () => {
    const tree = startTree(read());
    for (const creators of [null, new Map<string, CardCounts>(), new Map([[ME, { tasks: 6, groups: null }]])]) {
      const lines = startLines(tree, creators, PERSON, atFirst);
      expect(lines.filter((line) => line.kind === 'group').map((line) => line.count)).toEqual([null, null, null, null]);
    }
    expect(startLines(tree, null, PERSON, atFirst)[0]).toMatchObject({ counts: null });
    expect(startLines(tree, new Map([[ME, { tasks: 6, groups: null }]]), PERSON, atFirst)[0]).toMatchObject({
      counts: { tasks: 6, groups: null },
    });
  });

  it('keeps a card ungrouped when a cut dropped the only row of its task without a group', () => {
    // T3 of the person has no group, and the read cut its only main session: the rows that are left all have a group
    const cut = read(
      { ...GROUPS, 3: null },
      {
        sessions: ORDER.filter((n) => n !== 3).map((n) => session(30 + n, task(n), null)),
        sessionsCut: true,
      },
    );
    const tree = startTree(cut);
    expect(keys(tree)).not.toContain(id(33));
    expect(groupTasks(tree[0]!.children)).not.toBeNull();
    // decided over every listed task of the creator: one list
    const ungrouped = ungroupedCards(cut.tasks);
    expect([...ungrouped]).toEqual([ME]);
    const lines = startLines(tree, null, PERSON, atFirst, ungrouped);
    expect(lines.some((line) => line.kind === 'group')).toBe(false);
    expect(shape(lines)).toEqual([['node', ME, true], ...[5, 1, 2, 4, 6].map((n) => ['node', id(30 + n), true])]);
    // every task with a group: no card is ungrouped
    expect(ungroupedCards(read().tasks).size).toBe(0);
  });

  it('lists the tasks of a creator with a task without a group as one list', () => {
    const tree = startTree(
      read(
        { ...GROUPS, 3: null },
        { sessions: [...ORDER.map((n) => session(30 + n, task(n), null)), session(40, task(1), 31)] },
      ),
    );
    const figures = new Map([[ME, { tasks: 6, groups: null }]]);
    const lines = startLines(tree, figures, PERSON, (key, open) => (key === id(31) ? true : open));
    // the head, the tasks in the read's order, a task's subtree as far as it is open
    expect(shape(lines)).toEqual([
      ['node', ME, true],
      ...ORDER.flatMap((n) => [['node', id(30 + n), true], ...(n === 1 ? [['node', id(40), true]] : [])]),
    ]);
    expect(lines[0]).toMatchObject({ counts: { tasks: 6, groups: null } });
    expect(lines.filter((line) => line.kind === 'node').map((line) => line.row.depth)).toEqual([
      0, 1, 1, 2, 1, 1, 1, 1,
    ]);
  });

  it('opens the first group there is when a creator has neither waiting nor running tasks', () => {
    const groups = { 5: 'finished', 1: 'noagent', 2: 'noagent', 3: 'noagent', 4: 'noagent', 6: 'noagent' } as const;
    expect(shape(startLines(startTree(read(groups)), null, PERSON, atFirst))).toEqual([
      ['node', ME, true],
      ['group', 'noagent', null, true],
      ...[1, 2, 3, 4, 6].map((n) => ['node', id(30 + n), true]),
      ['group', 'finished', null, false],
    ]);
  });

  it("follows the person's choices: a card or group closed or opened, a task's subagents shown", () => {
    const tree = startTree(
      read(GROUPS, { sessions: [...ORDER.map((n) => session(30 + n, task(n), null)), session(40, task(1), 31)] }),
    );
    const choices = new Map<string, boolean>([
      [groupKey(ME, 'waiting'), false],
      [groupKey(ME, 'finished'), true],
      [id(31), true],
    ]);
    const lines = startLines(tree, null, PERSON, (key, open) => choices.get(key) ?? open);
    expect(shape(lines)).toEqual([
      ['node', ME, true],
      ['group', 'waiting', null, false],
      ['group', 'running', null, true],
      ['node', id(31), true],
      ['node', id(40), true],
      ['group', 'noagent', null, false],
      ['group', 'finished', null, true],
      ['node', id(35), true],
    ]);
    // the subagent keeps its depth below its task
    expect(lines.find((line) => line.kind === 'node' && line.row.node.key === id(40))).toMatchObject({
      row: { depth: 2 },
    });
    // a closed card shows its head alone, with the hub's figures
    const closed = startLines(tree, new Map([[ME, FIGURES]]), PERSON, (key, open) => key !== ME && open);
    expect(shape(closed)).toEqual([['node', ME, false]]);
    expect(closed[0]).toMatchObject({ counts: FIGURES });
    // without an own card the first card is open at first
    expect(shape(startLines(tree, null, 'someone else', atFirst))).toEqual(
      shape(startLines(tree, null, PERSON, atFirst)),
    );
  });

  it("opens only the person's own card at first, the other cards closed", () => {
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T2), pinned_at: null, creator: { kind: 'agent', id: AGENT, session: null }, group: 'running' },
          { task: row(T1), pinned_at: null, creator: { kind: 'user', id: PERSON, session: null }, group: 'running' },
        ],
        sessions: [session(1, T1, null), session(2, T2, null)],
      }),
    );
    expect(shape(startLines(tree, null, PERSON, atFirst))).toEqual([
      ['node', `agent:${AGENT}`, false],
      ['node', ME, true],
      ['group', 'running', null, true],
      ['node', id(1), true],
    ]);
  });

  it('gives a creator without a session of its tasks a card of its head alone', () => {
    const lines = startLines(startTree(starts({ sessions: [] })), new Map([[ME, FIGURES]]), PERSON, atFirst);
    expect(shape(lines)).toEqual([['node', ME, true]]);
    expect(lines[0]).toMatchObject({ counts: FIGURES });
  });

  it('groups the tasks below an orchestrator at the top like those below a person, with its figures', () => {
    const orchestrator = session(20, T3, null, FABLE, 0);
    const creator = { kind: 'agent' as const, id: AGENT, session: orchestrator };
    const tree = startTree(
      starts({
        tasks: [
          { task: row(T1), pinned_at: null, creator, group: 'finished' },
          { task: row(T2), pinned_at: null, creator, group: 'running' },
        ],
        sessions: [session(1, T1, null), session(2, T2, null)],
      }),
    );
    const figures = { tasks: 2, groups: { waiting: 0, running: 1, noagent: 0, finished: 1 } };
    const lines = startLines(tree, new Map([[`session:${id(20)}`, figures]]), PERSON, atFirst);
    expect(shape(lines)).toEqual([
      ['node', `session:${id(20)}`, true],
      ['group', 'running', 1, true],
      ['node', id(2), true],
      ['group', 'finished', 1, false],
    ]);
    expect(lines[0]).toMatchObject({ counts: figures });
  });
});

describe('the live channel', () => {
  const entry = (overrides: Record<string, unknown>): SessionEntry =>
    ({
      row: sessionRow({ org: ORG, wg: WG, me: { id: PERSON } as never }, overrides),
      transitions: [],
      estimatedAt: null,
    }) as never;

  // the shown tree: T1 with its record (working, seq 2 at second 50), T2 with an explicit null, T3 with a record whose
  // state this client does not know; the sessions of T1 (Fable) and T2 (Opus)
  const SHOWN = record(T1, 'working', 50, 2);
  const tree = starts({
    tasks: [
      {
        task: row(T1),
        pinned_at: null,
        creator: null,
        state: 'working',
        record: versionKey(SHOWN),
        group: 'running',
      },
      { task: row(T2), pinned_at: null, creator: null },
      { task: row(T3), pinned_at: null, creator: null, record: versionKey(record(T3, 'later', 45)) },
    ],
    sessions: [session(1, T1, null, FABLE), session(2, T2, null, OPUS)],
  });
  // an older hub: no field `attention`
  const older = starts({
    tasks: [{ task: row(T1), pinned_at: null, creator: null, recorded: false }],
    sessions: [session(1, T1, null, FABLE)],
  });
  const one = entry({ session_id: id(1), task_id: T1, model_id: FABLE });
  const snapshot = (sessions: Record<string, string | null> = {}, records: readonly AttentionRow[] = []): Sent => ({
    sessions: new Map(Object.entries(sessions)),
    records: new Map(records.map((item) => [item.task_id, versionKey(item)])),
  });
  const store = (sessions: readonly SessionEntry[], records: readonly AttentionRow[] = [], org = ORG) => ({
    sessions: Object.fromEntries(sessions.map((item) => [item.row.session_id, item])),
    records: Object.fromEntries(records.map((item) => [item.task_id, item])),
    orgs: Object.fromEntries(records.map((item) => [item.task_id, org])),
  });
  type Case = readonly [string, Sent, ReturnType<typeof store>, Starts | null, boolean];
  /** kind of change → whether it is a change the tree does not show (`changeSince`) */
  const CASES: readonly Case[] = [
    ['nothing came after the snapshot', snapshot({ [id(1)]: FABLE }), store([one]), tree, false],
    [
      'a session after the snapshot that the tree does not show',
      snapshot(),
      store([entry({ session_id: id(9), task_id: T1, parent_session_id: id(1) })]),
      tree,
      true,
    ],
    [
      'a session of a task created since',
      snapshot(),
      store([entry({ session_id: id(14), task_id: '0190f000-0000-7000-8000-000000000109', created_at: at(99) })]),
      tree,
      true,
    ],
    ['a session after the snapshot that the tree shows', snapshot(), store([one]), tree, false],
    [
      'a model changed since the snapshot, the tree shows the old one',
      snapshot({ [id(1)]: FABLE }),
      store([entry({ session_id: id(1), task_id: T1, model_id: OPUS })]),
      tree,
      true,
    ],
    [
      'a model changed while the read ran, the tree shows the new one',
      snapshot({ [id(1)]: OPUS }),
      store([one]),
      tree,
      false,
    ],
    [
      'a model the hub answered while the browser was offline',
      snapshot({ [id(1)]: OPUS }),
      store([entry({ session_id: id(1), task_id: T1, model_id: OPUS })]),
      tree,
      false,
    ],
    [
      'a listed session whose model the store does not name',
      snapshot(),
      store([entry({ session_id: id(2), task_id: T2, model_id: null })]),
      tree,
      false,
    ],
    [
      'a session of another organization',
      snapshot(),
      store([entry({ session_id: id(9), task_id: T1, org_id: WG })]),
      tree,
      false,
    ],
    ['a newer record of a listed task', snapshot({}, []), store([], [record(T1, 'done', 60)]), tree, true],
    ['the same updated_at and seq with another state', snapshot(), store([], [record(T1, 'done', 50, 2)]), tree, true],
    ['a record after the snapshot that the tree shows', snapshot(), store([], [SHOWN]), tree, false],
    [
      'explicit null: a record another page left before the snapshot',
      snapshot({}, [record(T2, 'waiting', 10)]),
      store([], [record(T2, 'waiting', 10)]),
      tree,
      false,
    ],
    [
      'explicit null: a record after the snapshot',
      snapshot({}, [record(T2, 'waiting', 10)]),
      store([], [record(T2, 'waiting', 11)]),
      tree,
      true,
    ],
    [
      'unknown state: a record the store held before the snapshot',
      snapshot({}, [record(T3, 'working', 40)]),
      store([], [record(T3, 'working', 40)]),
      tree,
      false,
    ],
    ['older hub: a record after the snapshot', snapshot(), store([], [record(T1, 'done', 99)]), older, false],
    [
      'a record of a task the tree does not list',
      snapshot(),
      store([], [record('0190f000-0000-7000-8000-000000000109', 'done', 99)]),
      tree,
      false,
    ],
    ['no tree: a session after the snapshot', snapshot(), store([one]), null, true],
    ['no tree: a record of the organization after the snapshot', snapshot(), store([], [SHOWN]), null, true],
    ['no tree: a record of another organization', snapshot(), store([], [SHOWN], WG), null, false],
    [
      'no tree: everything in the snapshot in that form',
      snapshot({ [id(1)]: FABLE }, [SHOWN]),
      store([one], [SHOWN]),
      null,
      false,
    ],
  ];
  /** state of the last attempt → whether the page reads again, given whether there is a change */
  const ATTEMPTS: readonly (readonly [string, Omit<Attempt, 'sent'>, (change: boolean) => boolean])[] = [
    ['after a read that succeeded', { failed: false, retry: false }, (change) => change],
    ['after a failed attempt', { failed: true, retry: false }, () => true],
    ['after the failed retry', { failed: true, retry: true }, (change) => change],
    ['after a retry that succeeded', { failed: false, retry: true }, (change) => change],
  ];

  it('reads again by one rule: kind of change × state of the last attempt', () => {
    for (const [name, sent, held, shown, change] of CASES) {
      expect(changeSince(sent, ORG, held, shown), name).toBe(change);
      for (const [state, attempt, expected] of ATTEMPTS)
        expect(readAgain({ sent, ...attempt }, ORG, held, shown), `${name}, ${state}`).toBe(expected(change));
    }
    // the tree is the read's alone: a live session never joins it
    expect(keys(startTree(tree))).not.toContain(id(9));
    expect(fromEntry(entry({ session_id: id(12), parent_session_id: 5 }))).toMatchObject({ parent_session_id: null });
  });

  it('takes the snapshot of the store as an attempt is sent: every session with its model, every record with its state', async () => {
    const t = await taskWorld();
    putSession(t.store, sessionRow(t, { session_id: id(7), task_id: T1, model_id: FABLE }) as SessionRow, [], 0);
    putSession(t.store, sessionRow(t, { session_id: id(8), task_id: T1, model_id: null }) as SessionRow, [], 0);
    putAttentionRows(t.store, t.org, [record(T1, 'done', 10, 3)]);
    const sent = sentFrom(t.store.getState());
    expect([...sent.sessions].sort()).toEqual([
      [id(7), FABLE],
      [id(8), null],
    ]);
    expect([...sent.records]).toEqual([[T1, `${at(10)} 3 done`]]);
    // the state is part of the version: two states at the same time and sequence are two versions
    expect(versionKey(record(T1, 'noagent', 10, 3))).not.toBe(versionKey(record(T1, 'done', 10, 3)));
    expect(versionKey({ updated_at: at(10), seq: 3 })).toBe(`${at(10)} 3 `);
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
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => body);
    const read = await loadStarts(t.context, t.org);
    expect(t.client.calls.map((call) => call.target)).toEqual([`/v1/orgs/${t.org}/session-starts`]);
    expect(read).toEqual({
      generatedAt: at(100),
      // an older hub names no state, record or group (and no field `attention` at all), and no figures
      tasks: [{ ...body.tasks[0], state: null, reason: null, record: null, recorded: false, group: null }],
      more: 3,
      sessions: [session(1, T1, null)],
      sessionsCut: true,
      totals: body.totals,
      creators: null,
    });
    expect(t.store.getState().tasks.tasks[T1]).toBeDefined();
    expect(t.store.getState().tasks.tasks[T2]).toBeUndefined();
  });

  it("takes each task's state, record and group from the answer and never puts a record into the shared store", async () => {
    const t = await taskWorld();
    // another page left records in the store: an older one of T1 with another state, one of T2 with a state, and a
    // newer one of T3 with a state the read does not name
    putAttentionRows(t.store, t.org, [record(T1, 'done', 10), record(T2, 'merge', 10), record(T3, 'working', 95)]);
    const before = t.store.getState().attention;
    const body = {
      generated_at: at(100),
      tasks: [
        {
          task: { ...taskRow(t, { task_id: T1 }), attention: record(T1, 'working', 80, 4) },
          pinned_at: null,
          creator: null,
          group: 'running',
        },
        // no record (an older hub sends no field at all)
        { task: { ...taskRow(t, { task_id: T2 }), attention: null }, pinned_at: null, creator: null, group: null },
        // a state this client does not know: no state, whatever the store holds
        {
          task: { ...taskRow(t, { task_id: T3 }), attention: record(T3, 'later', 80) },
          pinned_at: null,
          creator: null,
          group: null,
        },
        // a record of another task is not this task's
        {
          task: { ...taskRow(t, { task_id: id(105) }), attention: record(T1, 'done', 99) },
          pinned_at: null,
          creator: null,
        },
        // a record of a hub before the task states (no `work_state`): no state, its version kept
        {
          task: {
            ...taskRow(t, { task_id: id(106) }),
            attention: (({ work_state: _state, ...rest }) => rest)(record(id(106), 'done', 70)),
          },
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
    expect(read.tasks.map((item) => [item.task.task_id, item.state, item.record, item.recorded, item.group])).toEqual([
      [T1, 'working', `${at(80)} 4 working`, true, 'running'],
      [T2, null, null, true, null],
      // a state this client does not know: no state, but the record's version (with that state) is kept
      [T3, null, `${at(80)} 1 later`, true, null],
      [id(105), null, null, true, null],
      [id(106), null, `${at(70)} 1 `, true, null],
    ]);
    // the reason goes with the state
    expect(read.tasks.map((item) => item.reason)).toEqual(['working', null, null, null, null]);
    // the shared store is as it was: the read's records stay with the read
    expect(t.store.getState().attention).toBe(before);
    // the rows of the read and of the store carry no record
    expect(read.tasks.every((item) => !('attention' in item.task))).toBe(true);
    expect('attention' in t.store.getState().tasks.tasks[T1]!).toBe(false);
  });

  it("names no version and no state of the task's own record with an invalid updated_at or seq", async () => {
    const t = await taskWorld();
    const answer = (attention: unknown) => ({
      generated_at: at(100),
      tasks: [{ task: { ...taskRow(t, { task_id: T1 }), attention }, pinned_at: null, creator: null, group: null }],
      more: 0,
      sessions: [],
      sessions_cut: false,
      totals: { sessions: 0, models: [] },
    });
    for (const attention of [
      { ...record(T1, 'working', 10), updated_at: 'soon' },
      { ...record(T1, 'working', 10), seq: -1 },
      { ...record(T1, 'working', 10), seq: '3' },
    ]) {
      t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => answer(attention));
      const read = await loadStarts(t.context, t.org);
      expect(
        read.tasks.map((item) => [item.record, item.state, item.recorded]),
        JSON.stringify(attention),
      ).toEqual([[null, null, true]]);
    }
  });

  it("keeps the hub's figures of each card by the card's key, none in a cut read", async () => {
    const t = await taskWorld();
    const orchestrator = session(20, T3, null);
    const answer = (creators: unknown) => ({
      generated_at: at(100),
      tasks: [],
      more: 0,
      sessions: [],
      sessions_cut: false,
      totals: { sessions: 0, models: [] },
      creators,
    });
    const groups = { waiting: 1, running: 0, noagent: 0, finished: 2 };
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () =>
      answer([
        { creator: { kind: 'user', id: PERSON, session: null }, tasks: 3, groups },
        { creator: { kind: 'agent', id: AGENT, session: orchestrator }, tasks: 1, groups: null },
        { creator: null, tasks: 2, groups: null },
      ]),
    );
    const read = await loadStarts(t.context, t.org);
    expect([...read.creators!]).toEqual([
      [`user:${PERSON}`, { tasks: 3, groups }],
      [`session:${id(20)}`, { tasks: 1, groups: null }],
      ['unknown', { tasks: 2, groups: null }],
    ]);
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => answer(null));
    expect((await loadStarts(t.context, t.org)).creators).toBeNull();
  });

  it('takes the groups that tell a wait from rest where the hub names them', async () => {
    const t = await taskWorld();
    const groups = { waiting: 0, running: 0, noagent: 1, finished: 0 };
    const state_groups = { waiting: 0, running: 0, pending: 1, unknown: 0, noagent: 0, finished: 0 };
    const task = { task: taskRow(t, { task_id: T1 }), pinned_at: null, creator: null, group: 'noagent' };
    const answer = (item: unknown, count: unknown) => ({
      generated_at: at(100),
      tasks: [item],
      more: 0,
      sessions: [],
      sessions_cut: false,
      totals: { sessions: 0, models: [] },
      creators: [count],
    });
    const count = { creator: null, tasks: 1, groups, state_groups };
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => answer({ ...task, state_group: 'pending' }, count));
    const read = await loadStarts(t.context, t.org);
    expect(read.tasks.map((item) => item.group)).toEqual(['pending']);
    expect(read.creators!.get('unknown')).toEqual({ tasks: 1, groups: state_groups });
    for (const body of [
      answer({ ...task, state_group: 'later' }, count),
      answer({ ...task, group: 'pending' }, count),
      answer(task, { ...count, state_groups: groups }),
    ]) {
      t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => body);
      await expect(loadStarts(t.context, t.org)).rejects.toEqual(new HubError('unavailable', 200));
    }
  });

  it('returns the read but puts no task row into the store when the answer comes after a sign-out', async () => {
    const t = await taskWorld();
    const task = { ...taskRow(t, { task_id: T1 }), attention: { ...RECORD, task_id: T1 } };
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => {
      // a sign-out while the tree is read
      t.store.reset();
      return {
        generated_at: at(100),
        tasks: [{ task, pinned_at: null, creator: null, group: 'running' }],
        more: 0,
        sessions: [session(1, T1, null)],
        sessions_cut: false,
        totals: { sessions: 1, models: [] },
      };
    });
    const read = await loadStarts(t.context, t.org);
    expect(read.tasks.map((item) => [item.task.task_id, item.state, item.group])).toEqual([[T1, 'working', 'running']]);
    expect(read.sessions).toEqual([session(1, T1, null)]);
    expect(t.store.getState().tasks.tasks).toEqual({});
    expect(t.store.getState().attention.rows).toEqual({});
  });

  it('returns the read but puts no task row into the store when the caller no longer wants the answer', async () => {
    const t = await taskWorld();
    let wanted = true;
    t.client.on(`GET /v1/orgs/${t.org}/session-starts`, () => {
      // the page drops the tree (lost access) while the tree is read
      wanted = false;
      return {
        generated_at: at(100),
        tasks: [{ task: taskRow(t, { task_id: T1 }), pinned_at: null, creator: null }],
        more: 0,
        sessions: [],
        sessions_cut: false,
        totals: { sessions: 0, models: [] },
      };
    });
    const read = await loadStarts(t.context, t.org, () => wanted);
    expect(read.tasks.map((item) => item.task.task_id)).toEqual([T1]);
    expect(t.store.getState().tasks.tasks[T1]).toBeUndefined();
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
    const groups = { waiting: 0, running: 0, noagent: 0, finished: 1 };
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
      // the group of the round before, renamed
      { ...valid, tasks: [{ task: taskRow(t), pinned_at: null, creator: null, group: 'notstarted' }] },
      { ...valid, more: -1 },
      { ...valid, sessions: null },
      { ...valid, sessions: [{ ...session(1, T1, null), model_id: 5 }] },
      { ...valid, sessions_cut: 'no' },
      { ...valid, creators: 'x' },
      { ...valid, creators: [{ creator: null, tasks: 0, groups: null }] },
      { ...valid, creators: [{ creator: { kind: 'device', id: 'x', session: null }, tasks: 1, groups: null }] },
      { ...valid, creators: [{ creator: null, tasks: 1, groups: { ...groups, finished: -1 } }] },
      { ...valid, creators: [{ creator: null, tasks: 1, groups: { waiting: 0, running: 0, finished: 1 } }] },
      { ...valid, creators: [{ creator: null, tasks: 1, groups: { ...groups, later: 0 } }] },
      { ...valid, creators: [null] },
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
