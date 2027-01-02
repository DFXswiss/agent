// U-WEB-attention (loading the situation view, KOR-39): the pages of a group with their task rows (other orgs and
// malformed answers refused, failures recorded, paging, the refresh after a reconnect, nothing after a sign-out), the
// counters since local midnight at most once per second, the row of a task named only by a frame, and the operation
// behind a question.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  DONE_DAYS,
  ensureTask,
  groupTarget,
  loadAcross,
  loadGroup,
  loadGroupMore,
  loadQuestion,
  loadSummary,
  localMidnight,
  PAGE_SIZE,
  refreshAcross,
  refreshSummary,
  SUMMARY_MS,
} from '../../../src/core/attention/load';
import { formatTime } from '../../../src/core/encoding/time';
import { HubError } from '../../../src/core/net/signedFetch';
import { attentionGroup, type Category } from '../../../src/core/store/slices/attention';
import { T0 } from '../log/world';
import { taskRow, type TaskWorld, taskWorld } from '../tasks/world';
import { at, record } from './rows';

const item = (t: TaskWorld, task: string, overrides: Record<string, unknown> = {}) => ({
  task: taskRow(t, { task_id: task }),
  attention: record(task, overrides),
});

const group = (t: TaskWorld, category: Category = 'needs_decision') =>
  attentionGroup(t.store.getState().attention, t.org, category);

describe('targets and times', () => {
  it('asks for one category, the last 7 days of finished tasks, the cursor and the page size', () => {
    expect(groupTarget('o 1', 'blocked', null, T0)).toBe(
      `/v1/orgs/o%201/attention?category=blocked&limit=${PAGE_SIZE}`,
    );
    const since = encodeURIComponent(formatTime(T0 - DONE_DAYS * 86_400_000));
    expect(groupTarget('o', 'done', 'c', T0)).toBe(
      `/v1/orgs/o/attention?category=done&since=${since}&before=c&limit=50`,
    );
    // the list "No agent" of the overview: the open tasks of its categories, without a time window
    expect(groupTarget('o', 'no_agent', 'c', T0)).toBe('/v1/orgs/o/attention?overview=no_agent&before=c&limit=50');
    // a situation and the closed tasks (HOT-53)
    expect(groupTarget('o', 'situation:merge', null, T0)).toBe('/v1/orgs/o/attention?situation=merge&limit=50');
    expect(groupTarget('o', 'closed', null, T0, { owner: null, after: '2026-12-01T23:00:00.000Z' })).toBe(
      '/v1/orgs/o/attention?situation=closed&since=2026-12-01T23%3A00%3A00.000Z&limit=50',
    );
  });

  it('asks a narrowed group for the own tasks and the records since its bound', () => {
    expect(groupTarget('o', 'needs_decision', null, T0, { owner: 'me', after: null })).toBe(
      `/v1/orgs/o/attention?category=needs_decision&mine=1&limit=${PAGE_SIZE}`,
    );
    const after = formatTime(localMidnight(T0));
    expect(groupTarget('o', 'done', null, T0, { owner: null, after })).toBe(
      `/v1/orgs/o/attention?category=done&since=${encodeURIComponent(after)}&limit=${PAGE_SIZE}`,
    );
  });

  it('starts "today" at local midnight', () => {
    const midnight = localMidnight(T0);
    const date = new Date(midnight);
    expect([date.getHours(), date.getMinutes(), date.getSeconds(), date.getMilliseconds()]).toEqual([0, 0, 0, 0]);
    expect(T0 - midnight).toBeLessThan(86_400_000);
    expect(T0 - midnight).toBeGreaterThanOrEqual(0);
  });
});

describe('groups', () => {
  it('load the first and the next page with their task rows; other orgs are refused', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) =>
      target.includes('before=')
        ? { items: [item(t, 'c', { since: at(3) })], next_before: null }
        : {
            items: [
              item(t, 'a', { since: at(1) }),
              { ...item(t, 'x'), task: taskRow(t, { task_id: 'x', org_id: 'other' }) },
            ],
            next_before: 'cursor',
          },
    );
    expect(await loadGroup(t.context, t.org, 'needs_decision')).toBe(1);
    expect(group(t)).toMatchObject({ ids: ['a'], nextBefore: 'cursor', status: 'ready' });
    expect(t.store.getState().tasks.tasks.a).toBeDefined();
    expect(t.store.getState().tasks.tasks.x).toBeUndefined();
    expect(await loadGroupMore(t.context, t.org, 'needs_decision')).toBe(1);
    expect(group(t).ids).toEqual(['a', 'c']);
    expect(t.client.calls.at(-1)!.target).toContain('before=cursor');
    // no further page: nothing is requested
    expect(await loadGroupMore(t.context, t.org, 'needs_decision')).toBe(0);
    expect(t.client.calls).toHaveLength(2);
  });

  it('load a narrowed group apart from the whole category, by the person the hub says a record waits for', async () => {
    const t = await taskWorld();
    const mine = { owner: t.me.id, after: null };
    let fail = false;
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
      if (fail) throw new HubError('forbidden', 403);
      return target.includes('before=')
        ? { items: [item(t, 'c', { since: at(3), waits_for: t.me.id })], next_before: null }
        : { items: [item(t, 'a', { since: at(1), waits_for: t.me.id })], next_before: 'cursor' };
    });
    expect(await loadGroup(t.context, t.org, 'needs_decision', false, false, mine)).toBe(1);
    expect(t.client.calls.at(-1)!.target).toContain('mine=1');
    const narrowed = () => attentionGroup(t.store.getState().attention, t.org, 'needs_decision', mine);
    expect(narrowed()).toMatchObject({ ids: ['a'], nextBefore: 'cursor', status: 'ready' });
    expect(group(t).status).toBe('idle');
    expect(await loadGroupMore(t.context, t.org, 'needs_decision', mine)).toBe(1);
    expect(narrowed().ids).toEqual(['a', 'c']);
    fail = true;
    await loadGroup(t.context, t.org, 'needs_decision', false, false, mine);
    expect(narrowed()).toMatchObject({ status: 'error', code: 'forbidden' });
    expect(group(t).status).toBe('idle');
  });

  it('leave a loading group alone, record failures and refuse malformed answers', async () => {
    const t = await taskWorld();
    let answer: unknown = { items: [], next_before: null };
    let release: () => void = () => undefined;
    t.client.on(`GET /v1/orgs/${t.org}/attention`, () =>
      answer instanceof Error
        ? Promise.reject(answer)
        : new Promise((resolve) => {
            release = () => resolve(answer);
          }),
    );
    const first = loadGroup(t.context, t.org, 'blocked');
    expect(group(t, 'blocked').status).toBe('loading');
    expect(await loadGroup(t.context, t.org, 'blocked')).toBe(0);
    release();
    expect(await first).toBe(0);
    expect(group(t, 'blocked')).toMatchObject({ status: 'ready', ids: [] });
    answer = new HubError('forbidden', 403);
    await loadGroup(t.context, t.org, 'blocked');
    expect(group(t, 'blocked')).toMatchObject({ status: 'error', code: 'forbidden' });
    for (const bad of [
      null,
      { items: 'x', next_before: null },
      { items: [{ task: {}, attention: record('a') }], next_before: null },
      { items: [{ task: taskRow(t, { task_id: 'b' }), attention: record('a') }], next_before: null },
      { items: [], next_before: 1 },
    ]) {
      answer = bad;
      const load = loadGroup(t.context, t.org, 'working');
      release();
      await load;
      expect(group(t, 'working')).toMatchObject({ status: 'error', code: 'unavailable' });
    }
  });

  it('show a record with words of a newer hub as not known instead of refusing the list (ADR-4759)', async () => {
    const t = await taskWorld();
    const newer = {
      category: 'later',
      agent_state: 'later',
      since_kind: 'later',
      situation: 'later',
      work_state: 'later',
      next_action: 'later',
      ref_kind: 'later',
      overview: 'no_agent',
    };
    t.client.on(`GET /v1/orgs/${t.org}/attention`, () => ({
      items: [item(t, 'a', { category: 'blocked', overview: 'no_agent' }), item(t, 'b', newer)],
      next_before: null,
    }));
    expect(await loadGroup(t.context, t.org, 'no_agent')).toBe(2);
    const { attention } = t.store.getState();
    const list = attentionGroup(attention, t.org, 'no_agent');
    expect(list.status).toBe('ready');
    expect([...list.ids].sort()).toEqual(['a', 'b']);
    expect(attention.rows.b).toMatchObject({
      category: 'unknown',
      agent_state: 'unknown',
      since_kind: 'unknown',
      situation: 'unknown',
      work_state: 'unknown',
      next_action: null,
      ref_kind: null,
      ref_id: null,
    });
  });

  it('refresh after a reconnect without losing the loaded state, and write nothing after a sign-out', async () => {
    const t = await taskWorld();
    let fail = false;
    t.client.on(`GET /v1/orgs/${t.org}/attention`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { items: [item(t, 'a', { category: 'working', since: at(2) })], next_before: null };
    });
    await loadGroup(t.context, t.org, 'working', false, true);
    expect(group(t, 'working').ids).toEqual(['a']);
    fail = true;
    await loadGroup(t.context, t.org, 'working', false, true);
    expect(group(t, 'working')).toMatchObject({ status: 'ready', ids: ['a'] });
    fail = false;
    const load = loadGroup(t.context, t.org, 'done');
    t.store.reset();
    expect(await load).toBe(0);
    expect(group(t, 'done').status).toBe('idle');
    fail = true;
    const failing = loadGroup(t.context, t.org, 'done');
    t.store.reset();
    await failing;
    expect(group(t, 'done').status).toBe('idle');
  });

  it('a refresh answers a first page that still loads: the late failure or answer of that one is dropped', async () => {
    for (const late of ['failure', 'answer']) {
      const t = await taskWorld();
      let end: () => void = () => undefined;
      const answers = [
        new Promise((resolve, reject) => {
          const old = { items: [item(t, 'b', { category: 'working' })], next_before: null };
          end = () => (late === 'failure' ? reject(new HubError('unavailable', 503)) : resolve(old));
        }),
        { items: [item(t, 'a', { category: 'working' })], next_before: null },
      ];
      t.client.on(`GET /v1/orgs/${t.org}/attention`, () => answers.shift());
      const first = loadGroup(t.context, t.org, 'working');
      await loadGroup(t.context, t.org, 'working', false, true);
      expect(group(t, 'working')).toMatchObject({ status: 'ready', ids: ['a'] });
      end();
      expect(await first).toBe(0);
      expect(group(t, 'working')).toMatchObject({ status: 'ready', ids: ['a'], code: null });
    }
  });
});

describe('counters', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  const summary = {
    needs_decision: 2,
    needs_decision_mine: 1,
    blocked: 0,
    working: 3,
    done_since: 4,
    open_working: 3,
    open_waiting: 2,
    open_no_agent: 1,
    closed_since: 1,
    open_answer: 1,
    open_person: 0,
    open_merge: 1,
    open_decision: 0,
    open_stuck: 0,
    open_paused: 0,
    open_pull: 0,
    open_result: 1,
    open_todo: 0,
    open_total: 6,
  };

  it('over every org of the user load since local midnight as the hub sums them; failures keep the old ones', async () => {
    const t = await taskWorld();
    const across = { total: summary, orgs: [{ org_id: t.org, summary }] };
    let answer: unknown = across;
    t.client.on('GET /v1/me/attention/summary', () => {
      if (answer instanceof Error) throw answer;
      return answer;
    });
    await loadAcross(t.context);
    expect(t.store.getState().attention.across).toEqual(across);
    expect(t.store.getState().attention.summaries[t.org]).toEqual(summary);
    expect(t.client.calls[0]!.target).toBe(
      `/v1/me/attention/summary?since=${encodeURIComponent(formatTime(localMidnight(T0)))}`,
    );
    // a hub of before HOME-TOTALS (no open_total) and failures leave the counters as they were, marked as those of an
    // earlier read until the next good one
    const failed = () => t.store.getState().attention.acrossFailed;
    expect(failed()).toBe(false);
    answer = { ...across, total: { ...summary, open_total: undefined } };
    await loadAcross(t.context);
    expect(failed()).toBe(true);
    answer = new HubError('unavailable', 503);
    await loadAcross(t.context);
    expect(t.store.getState().attention.across).toEqual(across);
    expect(failed()).toBe(true);
    answer = across;
    await loadAcross(t.context);
    expect(failed()).toBe(false);
    const load = loadAcross(t.context);
    t.store.reset();
    await load;
    expect(t.store.getState().attention.across).toBeNull();
    // at most once per second, apart from the counters of each org
    t.clock.now += SUMMARY_MS;
    const calls = () => t.client.of('GET /v1/me/attention/summary').length;
    const before = calls();
    refreshAcross(t.context);
    refreshAcross(t.context);
    expect(calls()).toBe(before + 1);
  });

  it('over every org of the user are those of the newest read that ended, whatever order the reads end in', async () => {
    const t = await taskWorld();
    const waits = (count: number) => ({
      total: summary,
      orgs: [{ org_id: t.org, summary }],
      org_subscription_requests: count,
    });
    const ends: ((answer: unknown) => void)[] = [];
    t.client.on('GET /v1/me/attention/summary', () => new Promise((resolve) => ends.push(resolve)));
    /** Two reads side by side; the later one ends first, then the earlier one. */
    const crossed = async (later: unknown, earlier: unknown) => {
      const from = ends.length;
      const first = loadAcross(t.context);
      const second = loadAcross(t.context);
      ends[from + 1]!(later);
      await second;
      ends[from]!(earlier);
      await first;
      const { across, acrossFailed } = t.store.getState().attention;
      return [across?.org_subscription_requests, acrossFailed];
    };
    // no answer of a known form counts as a failure
    expect(await crossed(waits(2), waits(1))).toEqual([2, false]);
    expect(await crossed(waits(3), null)).toEqual([3, false]);
    expect(await crossed(null, waits(4))).toEqual([3, true]);
    // reads that end in their order count one after the other
    const read = loadAcross(t.context);
    ends.at(-1)!(waits(5));
    await read;
    expect(t.store.getState().attention).toMatchObject({ acrossFailed: false, across: waits(5) });
  });

  it('load since local midnight; failures and malformed answers keep the old ones', async () => {
    const t = await taskWorld();
    let answer: unknown = summary;
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => {
      if (answer instanceof Error) throw answer;
      return answer;
    });
    await loadSummary(t.context, t.org);
    expect(t.store.getState().attention.summaries[t.org]).toEqual(summary);
    expect(t.client.calls[0]!.target).toBe(
      `/v1/orgs/${t.org}/attention/summary?since=${encodeURIComponent(formatTime(localMidnight(T0)))}`,
    );
    answer = { ...summary, blocked: -1 };
    await loadSummary(t.context, t.org);
    answer = new HubError('unavailable', 503);
    await loadSummary(t.context, t.org);
    expect(t.store.getState().attention.summaries[t.org]).toEqual(summary);
    // an answer after a sign-out writes nothing
    answer = summary;
    const load = loadSummary(t.context, t.org);
    t.store.reset();
    await load;
    expect(t.store.getState().attention.summaries).toEqual({});
  });

  it('are asked at most once per second; a burst costs one more request at its end', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => summary);
    const calls = () => t.client.of(`GET /v1/orgs/${t.org}/attention/summary`).length;
    refreshSummary(t.context, t.org);
    expect(calls()).toBe(1);
    t.clock.now += 100;
    refreshSummary(t.context, t.org);
    refreshSummary(t.context, t.org);
    expect(calls()).toBe(1);
    t.clock.now += SUMMARY_MS - 100;
    vi.advanceTimersByTime(SUMMARY_MS - 100);
    expect(calls()).toBe(2);
    t.clock.now += SUMMARY_MS;
    refreshSummary(t.context, t.org);
    expect(calls()).toBe(3);
  });

  it('wait while the tab is hidden and are read once, at once, when it is shown (ADR-1191)', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/attention/summary`, () => summary);
    const calls = () => t.client.of(`GET /v1/orgs/${t.org}/attention/summary`).length;
    // the core runs without a DOM: a document of its own that is hidden until the test shows it
    const page = Object.assign(new EventTarget(), { visibilityState: 'hidden' as DocumentVisibilityState });
    vi.stubGlobal('document', page);
    try {
      for (let index = 0; index < 50; index += 1) {
        refreshSummary(t.context, t.org);
        t.clock.now += SUMMARY_MS;
        vi.advanceTimersByTime(SUMMARY_MS);
      }
      expect(calls()).toBe(0);
      page.dispatchEvent(new Event('visibilitychange')); // a change that leaves it hidden reads nothing
      expect(calls()).toBe(0);
      page.visibilityState = 'visible';
      page.dispatchEvent(new Event('visibilitychange'));
      expect(calls()).toBe(1);
      refreshSummary(t.context, t.org);
      t.clock.now += SUMMARY_MS;
      vi.advanceTimersByTime(SUMMARY_MS);
      expect(calls()).toBe(2);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('task rows and questions', () => {
  it('load a task named only by a frame once; a failure is forgotten', async () => {
    const t = await taskWorld();
    let fail = true;
    t.client.on('GET /v1/tasks/a', () => {
      if (fail) throw new HubError('unavailable', 503);
      return { task: taskRow(t, { task_id: 'a' }), sessions: [] };
    });
    expect(await ensureTask(t.context, 'a')).toBeNull();
    fail = false;
    const first = ensureTask(t.context, 'a');
    expect(ensureTask(t.context, 'a')).toBe(first);
    await first;
    expect(t.store.getState().tasks.tasks.a).toBeDefined();
    expect(t.client.of('GET /v1/tasks/a')).toHaveLength(2);
  });

  it('load the operation and its sealed parameters', async () => {
    const t = await taskWorld();
    const op = '0190f000-0000-7000-8000-0000000000b1';
    t.client.on(`GET /v1/operations/${op}`, () => ({
      operation: {
        operation_id: op,
        org_id: t.org,
        wg_id: t.wg,
        task_id: 'a',
        session_id: 's',
        device_id: 'd',
        actor_id: 'd',
        type: 'human.question',
        state: 'succeeded',
        error_code: null,
        retryable: false,
        duplicate_of: null,
        attempt: 1,
        params_event_id: null,
        result_event_id: null,
        created_at: at(0),
        decided_at: null,
        started_at: null,
        finished_at: null,
      },
      transitions: [],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    await loadQuestion(t.context, taskRow(t, { task_id: 'a' }) as never, op);
    expect(t.store.getState().operations.rows[op]!.type).toBe('human.question');
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)[0]!.target).toContain(`task=a&ref=${op}`);
  });
});
