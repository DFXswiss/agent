// KOR-52 (ADR-095 section 5, 06-web.md section 4.0a): loading the situation view by person – the person rows and a
// person's main agents, page by page (targets, cursors, malformed answers and other orgs' or people's tasks refused,
// failures recorded, the refresh after a reconnect, nothing after a sign-out), the order of the view and the
// attention record of an agent.
import { describe, expect, it, vi } from 'vitest';
import { agentsTarget, loadMainAgents, selectAgentAttention, selectAgentIds } from '../../../src/core/agents/ofPerson';
import { isPersonRow, loadPeople, orderPeople, PAGE_SIZE, peopleTarget } from '../../../src/core/agents/people';
import { HubError } from '../../../src/core/net/signedFetch';
import { flushAttention, queueAttention } from '../../../src/core/store/slices/attention';
import { agentList, peopleList, personOpen, setPersonOpen } from '../../../src/core/agents/state';
import type { PersonRow } from '../../../src/core/store/slices/mainAgents';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { at, record } from '../attention/rows';
import { taskRow, type TaskWorld, taskWorld } from '../tasks/world';

const OWNER = '0190f000-0000-7000-8000-0000000000c1';

const person = (owner: string, overrides: Partial<PersonRow> = {}): PersonRow => ({
  owner_id: owner,
  agents: 3,
  needs_decision: 1,
  blocked: 0,
  working: 2,
  subagents_active: 4,
  ...overrides,
});

const people = (t: TaskWorld) => peopleList(t.store.getState().mainAgents, t.org);
const agents = (t: TaskWorld, owner = OWNER) => agentList(t.store.getState().mainAgents, t.org, owner);

const agentItem = (t: TaskWorld, task: string, minute: number, attention: unknown = null, row = {}) => ({
  task: taskRow(t, { task_id: task, owner_id: OWNER, last_activity_at: at(minute), ...row }),
  attention,
});

describe('targets', () => {
  it("page the people after an owner and a person's agents before a cursor", () => {
    expect(peopleTarget('o 1', null)).toBe(`/v1/orgs/o%201/people/agents?limit=${PAGE_SIZE}`);
    expect(peopleTarget('o', 'u')).toBe('/v1/orgs/o/people/agents?after=u&limit=50');
    expect(agentsTarget('o', 'u', null, 10)).toBe('/v1/orgs/o/main-agents?owner=u&limit=10');
    expect(agentsTarget('o', 'u', 'c', 50)).toBe('/v1/orgs/o/main-agents?owner=u&before=c&limit=50');
  });

  it('accept only well-formed person rows', () => {
    expect(isPersonRow(person(OWNER))).toBe(true);
    // the counts a newer hub names
    expect(isPersonRow({ ...person(OWNER), pending: 0, unknown: 2 })).toBe(true);
    expect(isPersonRow({ ...person(OWNER), unknown: -1 })).toBe(false);
    expect(isPersonRow(null)).toBe(false);
    expect(isPersonRow({ ...person(OWNER), owner_id: '' })).toBe(false);
    expect(isPersonRow({ ...person(OWNER), owner_id: 7 })).toBe(false);
    expect(isPersonRow({ ...person(OWNER), blocked: -1 })).toBe(false);
    expect(isPersonRow({ ...person(OWNER), working: 1.5 })).toBe(false);
  });
});

describe('people', () => {
  it('load the first and the next page; a person on two pages is listed once', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/people/agents`, (_body, target) =>
      target.includes('after=')
        ? { people: [person('b', { agents: 9 }), person('c')], next_after: null }
        : { people: [person('me'), person('b')], next_after: 'b' },
    );
    expect(await loadPeople(t.context, t.org)).toBe(2);
    expect(people(t)).toMatchObject({ owners: ['me', 'b'], nextAfter: 'b', status: 'ready', code: null });
    expect(await loadPeople(t.context, t.org, true)).toBe(2);
    expect(people(t).owners).toEqual(['me', 'b', 'c']);
    expect(people(t).rows.b!.agents).toBe(9);
    expect(t.client.calls.at(-1)!.target).toContain('after=b');
    // no further page: nothing is requested
    expect(await loadPeople(t.context, t.org, true)).toBe(0);
    expect(t.client.calls).toHaveLength(2);
    // from its first page again: the list held every person, so it is read to its end before it is replaced
    expect(await loadPeople(t.context, t.org)).toBe(4);
    expect(people(t)).toMatchObject({ owners: ['me', 'b', 'c'], nextAfter: null });
    expect(t.client.calls).toHaveLength(4);
  });

  it('read every page the list holds again after a reconnect, and drop a page asked for before that', async () => {
    const t = await taskWorld();
    const names = Array.from({ length: 2 * PAGE_SIZE + 20 }, (_, at) => `p${String(at).padStart(3, '0')}`);
    const waiting: (() => void)[] = [];
    let hold = false;
    t.client.on(`GET /v1/orgs/${t.org}/people/agents`, async (_body, target) => {
      const after = new URLSearchParams(target.split('?')[1]).get('after');
      const behind = names.filter((name) => after === null || name > after);
      const page = behind.slice(0, PAGE_SIZE);
      const answer = {
        people: page.map((name) => person(name)),
        next_after: behind.length > PAGE_SIZE ? page.at(-1)! : null,
      };
      if (hold && after === 'p098') await new Promise<void>((done) => waiting.push(done));
      return answer;
    });
    await loadPeople(t.context, t.org);
    await loadPeople(t.context, t.org, true);
    expect(people(t)).toMatchObject({ owners: names.slice(0, 2 * PAGE_SIZE), nextAfter: 'p099' });
    // both pages again, not the first one alone
    names.unshift('new');
    expect(await loadPeople(t.context, t.org, false, true)).toBe(2 * PAGE_SIZE);
    expect(people(t)).toMatchObject({ owners: names.slice(0, 2 * PAGE_SIZE), nextAfter: 'p098', status: 'ready' });
    // a page of the old list never joins a list that was read again meanwhile: the pages between would be missing
    hold = true;
    const late = loadPeople(t.context, t.org, true);
    await vi.waitFor(() => expect(waiting).toHaveLength(1));
    names.splice(0, names.length, 'x', 'y');
    await loadPeople(t.context, t.org, false, true);
    waiting[0]!();
    expect(await late).toBe(0);
    expect(people(t)).toMatchObject({ owners: ['x', 'y'], nextAfter: null, status: 'ready' });
  });

  it('leave a loading list alone, record failures, refuse malformed answers, refresh quietly', async () => {
    const t = await taskWorld();
    let answer: () => unknown = () => ({ people: [person('a')], next_after: null });
    t.client.on(`GET /v1/orgs/${t.org}/people/agents`, () => answer());
    const first = loadPeople(t.context, t.org);
    expect(await loadPeople(t.context, t.org)).toBe(0);
    expect(await first).toBe(1);
    for (const bad of [
      null,
      { people: 'x', next_after: null },
      { people: [{ owner_id: 'a' }], next_after: null },
      { people: [], next_after: 7 },
    ]) {
      answer = () => bad;
      expect(await loadPeople(t.context, t.org)).toBe(0);
      expect(people(t)).toMatchObject({ status: 'error', code: 'unavailable', owners: ['a'] });
    }
    answer = () => {
      throw new HubError('forbidden', 403);
    };
    expect(await loadPeople(t.context, t.org)).toBe(0);
    expect(people(t).code).toBe('forbidden');
    // a refresh that fails leaves the list as it was
    expect(await loadPeople(t.context, t.org, false, true)).toBe(0);
    expect(people(t).code).toBe('forbidden');
    answer = () => ({ people: [person('z')], next_after: null });
    expect(await loadPeople(t.context, t.org, false, true)).toBe(1);
    expect(people(t)).toMatchObject({ owners: ['z'], status: 'ready' });
  });

  it('write nothing after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/people/agents`, () => {
      t.store.reset();
      return { people: [person('a')], next_after: null };
    });
    expect(await loadPeople(t.context, t.org)).toBe(0);
    expect(people(t).owners).toEqual([]);
    t.client.on(`GET /v1/orgs/${t.org}/people/agents`, () => {
      t.store.reset();
      throw new HubError('unavailable', 503);
    });
    expect(await loadPeople(t.context, t.org)).toBe(0);
    expect(people(t).status).toBe('idle');
  });
});

describe('main agents', () => {
  it('load the pages of one person with their tasks and attention; other orgs and people are refused', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, (_body, target) =>
      target.includes('before=')
        ? { items: [agentItem(t, 'c', 1)], next_before: null }
        : {
            items: [
              agentItem(t, 'a', 5, record('a', { category: 'working', reason: 'working' })),
              agentItem(t, 'b', 4),
              agentItem(t, 'x', 3, null, { org_id: 'other' }),
              agentItem(t, 'y', 3, null, { owner_id: 'someone-else' }),
            ],
            next_before: 'cur',
          },
    );
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE)).toBe(2);
    expect(agents(t)).toMatchObject({ ids: ['a', 'b'], nextBefore: 'cur', status: 'ready' });
    expect(t.client.calls[0]!.target).toContain(`owner=${OWNER}`);
    expect(t.store.getState().tasks.tasks.a).toBeDefined();
    expect(t.store.getState().tasks.tasks.x).toBeUndefined();
    expect(t.store.getState().tasks.tasks.y).toBeUndefined();
    expect(t.store.getState().mainAgents.attention.a!.reason).toBe('working');
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE, true)).toBe(1);
    expect(agents(t).ids).toEqual(['a', 'b', 'c']);
    expect(t.client.calls.at(-1)!.target).toContain('before=cur');
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE, true)).toBe(0);
    expect(t.client.calls).toHaveLength(2);
    // another person's list is its own
    expect(agents(t, 'someone-else').status).toBe('idle');
  });

  it('read every page the list holds again after a reconnect, and drop a page asked for before that', async () => {
    const t = await taskWorld();
    const names = Array.from({ length: 7 }, (_, at) => `a${at}`);
    const waiting: (() => void)[] = [];
    let hold = false;
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, async (_body, target) => {
      const start = Number(new URLSearchParams(target.split('?')[1]).get('before') ?? 0);
      const answer = {
        items: names.slice(start, start + 2).map((name) => agentItem(t, name, 1)),
        next_before: start + 2 < names.length ? String(start + 2) : null,
      };
      if (hold && start === 4) await new Promise<void>((done) => waiting.push(done));
      return answer;
    });
    const read = (more: boolean, refresh = false) =>
      loadMainAgents(t.context, t.org, OWNER, 2, more, refresh ? 'held' : null);
    await read(false);
    await read(true);
    expect(agents(t)).toMatchObject({ ids: ['a0', 'a1', 'a2', 'a3'], nextBefore: '4' });
    // both pages again, not the first one alone
    names.unshift('new');
    expect(await read(false, true)).toBe(4);
    expect(agents(t)).toMatchObject({ ids: ['new', 'a0', 'a1', 'a2'], nextBefore: '4', status: 'ready' });
    // a page of the old list never joins a list that was read again meanwhile: the pages between would be missing
    hold = true;
    const late = read(true);
    await vi.waitFor(() => expect(waiting).toHaveLength(1));
    names.splice(0, names.length, 'x', 'y');
    await read(false, true);
    waiting[0]!();
    expect(await late).toBe(0);
    expect(agents(t)).toMatchObject({ ids: ['x', 'y'], nextBefore: null, status: 'ready' });
  });

  it('leave a loading list alone, record failures, refuse malformed answers, refresh quietly', async () => {
    const t = await taskWorld();
    let answer: () => unknown = () => ({ items: [agentItem(t, 'a', 1)], next_before: null });
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, () => answer());
    const first = loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE);
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE)).toBe(0);
    expect(await first).toBe(1);
    for (const bad of [
      null,
      { items: 'x', next_before: null },
      { items: [{ task: {}, attention: null }], next_before: null },
      { items: [agentItem(t, 'a', 1, record('other'))], next_before: null },
      { items: [agentItem(t, 'a', 1, { task_id: 'a' })], next_before: null },
      { items: [], next_before: 7 },
    ]) {
      answer = () => bad;
      expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE)).toBe(0);
      expect(agents(t)).toMatchObject({ status: 'error', code: 'unavailable', ids: ['a'] });
    }
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE, false, 'held')).toBe(0);
    expect(agents(t).status).toBe('error');
    answer = () => ({ items: [agentItem(t, 'b', 2)], next_before: null });
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE, false, 'held')).toBe(1);
    expect(agents(t)).toMatchObject({ ids: ['b'], status: 'ready' });
    // a word of a newer hub is no malformed answer: that agent reads "Not known" (ADR-4759)
    const newer = { ...record('c'), category: 'later', agent_state: 'later' };
    answer = () => ({ items: [agentItem(t, 'b', 2), agentItem(t, 'c', 1, newer)], next_before: null });
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE, false, 'held')).toBe(2);
    expect(agents(t)).toMatchObject({ ids: ['b', 'c'], status: 'ready' });
    expect(t.store.getState().mainAgents.attention.c).toMatchObject({ category: 'unknown', agent_state: 'unknown' });
  });

  it('write nothing after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, () => {
      t.store.reset();
      return { items: [agentItem(t, 'a', 1)], next_before: null };
    });
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE)).toBe(0);
    expect(agents(t).ids).toEqual([]);
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, () => {
      t.store.reset();
      throw new HubError('unavailable', 503);
    });
    expect(await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE)).toBe(0);
    expect(agents(t).status).toBe('idle');
  });
});

describe('the preview of a person', () => {
  it('reads its ten agents again after a reconnect and no more, whatever the full list left in the store', async () => {
    const t = await taskWorld();
    const names = Array.from({ length: 120 }, (_, index) => `a${index}`);
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1]);
      const start = Number(query.get('before') ?? 0);
      const end = start + Number(query.get('limit'));
      return { items: names.slice(start, end).map((name) => agentItem(t, name, 1)), next_before: String(end) };
    });
    await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE);
    expect(agents(t).ids).toHaveLength(PAGE_SIZE);
    expect(await loadMainAgents(t.context, t.org, OWNER, 10, false, 'first')).toBe(10);
    expect(t.client.calls.slice(1).map((call) => call.target)).toEqual([agentsTarget(t.org, OWNER, null, 10)]);
    expect(agents(t)).toMatchObject({ ids: names.slice(0, 10), nextBefore: '10', status: 'ready' });
  });
});

const LISTS = [
  {
    name: 'people',
    route: (t: TaskWorld) => `GET /v1/orgs/${t.org}/people/agents`,
    read: (t: TaskWorld, more: boolean, refresh = false) => loadPeople(t.context, t.org, more, refresh),
    page: (_t: TaskWorld, ids: string[], next: string | null): unknown => ({
      people: ids.map((id) => person(id)),
      next_after: next,
    }),
    list: (t: TaskWorld) => {
      const { owners, nextAfter, status, code } = people(t);
      return { ids: owners, next: nextAfter, status, code };
    },
  },
  {
    name: 'main agents',
    route: (t: TaskWorld) => `GET /v1/orgs/${t.org}/main-agents`,
    read: (t: TaskWorld, more: boolean, refresh = false) =>
      loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE, more, refresh ? 'held' : null),
    page: (t: TaskWorld, ids: string[], next: string | null): unknown => ({
      items: ids.map((id) => agentItem(t, id, 1)),
      next_before: next,
    }),
    list: (t: TaskWorld) => {
      const { ids, nextBefore, status, code } = agents(t);
      return { ids, next: nextBefore, status, code };
    },
  },
];

describe.each(LISTS)('late answers of the list of $name', ({ route, read, page, list }) => {
  /** A world whose reads the test answers one by one, in the order they were asked for. */
  async function asked() {
    const t = await taskWorld();
    const reads: { readonly resolve: (value: unknown) => void; readonly reject: (error: Error) => void }[] = [];
    t.client.on(route(t), () => new Promise((resolve, reject) => reads.push({ resolve, reject })));
    const ask = async (more: boolean, refresh = false) => {
      const before = reads.length;
      const done = read(t, more, refresh);
      await vi.waitFor(() => expect(reads).toHaveLength(before + 1));
      return { done, ...reads[before]! };
    };
    const first = await ask(false);
    first.resolve(page(t, ['a', 'b'], 'b'));
    await first.done;
    return { t, ask };
  }

  it('drops a further page of the replaced list, also with the same cursor', async () => {
    const { t, ask } = await asked();
    const late = await ask(true);
    const again = await ask(false, true);
    again.resolve(page(t, ['a', 'b'], 'b'));
    expect(await again.done).toBe(2);
    late.resolve(page(t, ['gone'], null));
    expect(await late.done).toBe(0);
    expect(list(t)).toEqual({ ids: ['a', 'b'], next: 'b', status: 'ready', code: null });
    // the tail as it is now comes with the next read
    const next = await ask(true);
    next.resolve(page(t, ['c'], null));
    expect(await next.done).toBe(1);
    expect(list(t)).toEqual({ ids: ['a', 'b', 'c'], next: null, status: 'ready', code: null });
  });

  it('drops a failure of the replaced list', async () => {
    for (const more of [true, false]) {
      const { t, ask } = await asked();
      const late = await ask(more);
      const again = await ask(false, true);
      again.resolve(page(t, ['a', 'b', 'c'], null));
      await again.done;
      late.reject(new HubError('unavailable', 503));
      expect(await late.done).toBe(0);
      expect(list(t)).toEqual({ ids: ['a', 'b', 'c'], next: null, status: 'ready', code: null });
    }
  });

  it('reads the first page again after a failed first read, and the further page after a failed further one', async () => {
    const { t, ask } = await asked();
    const target = () => t.client.calls.at(-1)!.target;
    const failed = await ask(false);
    failed.reject(new HubError('unavailable', 503));
    await failed.done;
    expect(list(t)).toEqual({ ids: ['a', 'b'], next: 'b', status: 'error', code: 'unavailable' });
    // the rows held are older than the failed read: their further page is not asked for
    const again = await ask(true);
    expect(target()).not.toMatch(/(after|before)=/);
    again.resolve(page(t, ['new', 'a'], 'a'));
    await again.done;
    expect(list(t)).toEqual({ ids: ['new', 'a'], next: 'a', status: 'ready', code: null });
    const further = await ask(true);
    further.reject(new HubError('unavailable', 503));
    await further.done;
    const retried = await ask(true);
    expect(target()).toMatch(/(after|before)=a/);
    retried.resolve(page(t, ['b'], null));
    await retried.done;
    expect(list(t)).toEqual({ ids: ['new', 'a', 'b'], next: null, status: 'ready', code: null });
  });

  it('starts over while a further page loads, whose answer or failure is dropped', async () => {
    for (const ends of ['answers', 'fails']) {
      const { t, ask } = await asked();
      const late = await ask(true);
      const again = await ask(false);
      if (ends === 'answers') late.resolve(page(t, ['gone'], null));
      else late.reject(new HubError('unavailable', 503));
      expect(await late.done).toBe(0);
      expect(list(t)).toEqual({ ids: ['a', 'b'], next: 'b', status: 'loading', code: null });
      // while it starts over, nothing else is asked for
      expect(await read(t, false)).toBe(0);
      expect(await read(t, true)).toBe(0);
      again.resolve(page(t, ['new', 'a'], 'a'));
      expect(await again.done).toBe(2);
      expect(list(t)).toEqual({ ids: ['new', 'a'], next: 'a', status: 'ready', code: null });
    }
  });

  it('keeps the later of two reads that start the list over', async () => {
    const { t, ask } = await asked();
    const older = await ask(false, true);
    const newer = await ask(false, true);
    newer.resolve(page(t, ['new'], null));
    expect(await newer.done).toBe(1);
    older.resolve(page(t, ['a', 'b'], 'b'));
    expect(await older.done).toBe(0);
    expect(list(t)).toEqual({ ids: ['new'], next: null, status: 'ready', code: null });
  });
});

describe('order and selectors', () => {
  it('puts the user first, the others by name, then by ID', () => {
    const names: Record<string, string> = { a: 'Zoe', b: 'Anna', c: 'Anna', me: 'Zed' };
    expect(orderPeople(['a', 'c', 'me', 'b'], 'me', (id) => names[id]!)).toEqual(['me', 'b', 'c', 'a']);
    expect(orderPeople(['a', 'b'], null, (id) => names[id]!)).toEqual(['b', 'a']);
  });

  it('lists the open agents newest activity first and keeps the array while nothing changed', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, () => ({
      items: [agentItem(t, 'a', 5), agentItem(t, 'b', 4), agentItem(t, 'c', 3)],
      next_before: null,
    }));
    const select = selectAgentIds(t.org, OWNER);
    expect(select(t.store.getState())).toEqual([]);
    await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE);
    const first = select(t.store.getState());
    expect(first).toEqual(['a', 'b', 'c']);
    expect(select(t.store.getState())).toBe(first);
    // a change elsewhere keeps the array
    putTasks(t.store, [taskRow(t, { task_id: 'z', last_activity_at: at(9) }) as TaskRow]);
    expect(select(t.store.getState())).toBe(first);
    // newer activity moves an agent up, a closed one leaves the list
    putTasks(t.store, [taskRow(t, { task_id: 'c', owner_id: OWNER, last_activity_at: at(8) }) as TaskRow]);
    expect(select(t.store.getState())).toEqual(['c', 'a', 'b']);
    putTasks(t.store, [
      taskRow(t, { task_id: 'a', owner_id: OWNER, last_activity_at: at(9), state: 'closed' }) as TaskRow,
    ]);
    expect(select(t.store.getState())).toEqual(['c', 'b']);
    // a list whose tasks are all unknown is empty
    t.store.update('tasks', (state) => ({ ...state, tasks: {} }));
    expect(select(t.store.getState())).toEqual([]);
  });

  it('takes the newer of the live and the paged attention record', async () => {
    const t = await taskWorld();
    const select = selectAgentAttention('a');
    expect(select(t.store.getState())).toBeNull();
    t.client.on(`GET /v1/orgs/${t.org}/main-agents`, () => ({
      items: [agentItem(t, 'a', 1, record('a', { reason: 'approval', updated_at: at(5) }))],
      next_before: null,
    }));
    await loadMainAgents(t.context, t.org, OWNER, PAGE_SIZE);
    expect(select(t.store.getState())!.reason).toBe('approval');
    t.store.update('session', (session) => ({ ...session, activeOrg: t.org }));
    queueAttention(t.store, record('a', { reason: 'question', updated_at: at(3) }));
    flushAttention(t.store);
    expect(select(t.store.getState())!.reason).toBe('approval');
    queueAttention(t.store, record('a', { reason: 'question', updated_at: at(7) }));
    flushAttention(t.store);
    expect(select(t.store.getState())!.reason).toBe('question');
    queueAttention(t.store, record('b', { reason: 'question' }));
    flushAttention(t.store);
    expect(selectAgentAttention('b')(t.store.getState())!.reason).toBe('question');
  });
});

describe('open rows', () => {
  it('are kept per org and owner until closed', async () => {
    const t = await taskWorld();
    const open = (org: string, owner: string) => personOpen(t.store.getState().mainAgents, org, owner);
    expect(open(t.org, OWNER)).toBe(false);
    setPersonOpen(t.store, t.org, OWNER, true);
    setPersonOpen(t.store, t.org, OWNER, true);
    expect(open(t.org, OWNER)).toBe(true);
    expect(open('other-org', OWNER)).toBe(false);
    setPersonOpen(t.store, t.org, OWNER, false);
    expect(open(t.org, OWNER)).toBe(false);
    expect(t.store.getState().mainAgents.open).toEqual({});
  });
});
