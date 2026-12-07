// U-WEB-credentials (WEB-10): quota bars from `GET /v1/me/quotas` (newest read per window, ordered 5 h, week, per
// model), the usage counters per session and the task totals of the usage strip as the hub sends them (slice `usage`).
import { describe, expect, it } from 'vitest';
import {
  barShare,
  freePercent,
  loadQuotas,
  orderedWindows,
  quotaBar,
  quotaBars,
} from '../../../src/core/credentials/quotas';
import { applyFrame, frameHandlers } from '../../../src/core/net/frames';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import {
  isSessionUsage,
  putTaskTotals,
  putTaskUsage,
  putUsage,
  type SessionUsage,
  taskUsageOf,
} from '../../../src/core/store/slices/usage';
import { credWorld } from './world';

const row = (overrides: Record<string, unknown> = {}) => ({
  window: 'five_hour',
  used_percent: 42.5,
  resets_at: '2026-11-21T15:00:00.000Z',
  severity: null,
  fetched_at: '2026-11-21T12:00:00.000Z',
  device_id: '0190f000-0000-7000-8000-000000000001',
  ...overrides,
});

describe('quota bars', () => {
  it('parses rows and drops malformed ones', () => {
    expect(quotaBar(row())).toEqual({
      window: 'five_hour',
      model: null,
      usedPercent: 42.5,
      resetsAt: Date.parse('2026-11-21T15:00:00.000Z'),
      severity: null,
      fetchedAt: Date.parse('2026-11-21T12:00:00.000Z'),
    });
    expect(quotaBar(row({ window: 'weekly:claude-opus-4-1', resets_at: null, severity: 'warning' }))).toMatchObject({
      model: 'claude-opus-4-1',
      resetsAt: null,
      severity: 'warning',
    });
    for (const broken of [
      'x',
      row({ window: 'daily' }),
      row({ window: 3 }),
      row({ used_percent: -1 }),
      row({ used_percent: 'a' }),
      row({ used_percent: Infinity }),
      row({ fetched_at: 'x' }),
      row({ fetched_at: 3 }),
      row({ resets_at: 'soon' }),
    ]) {
      expect(quotaBar(broken)).toBeNull();
    }
  });

  it('keeps the newest read per window, ordered', () => {
    const bars = quotaBars([
      row({ window: 'weekly:b-model' }),
      row({ window: 'seven_day', used_percent: 10 }),
      row({ window: 'weekly:a-model' }),
      row({ used_percent: 99, fetched_at: '2026-11-21T11:00:00.000Z' }),
      row({ used_percent: 50, fetched_at: '2026-11-21T12:30:00.000Z' }),
      row({ used_percent: 1, fetched_at: '2026-11-21T12:10:00.000Z' }),
      row({ window: 'weekly:a-model', used_percent: 3 }),
      'junk',
    ]);
    expect(bars.map((bar) => [bar.window, bar.usedPercent])).toEqual([
      ['five_hour', 50],
      ['seven_day', 10],
      ['weekly:a-model', 42.5],
      ['weekly:b-model', 42.5],
    ]);
    // what is left, for the meter: before the reset
    const before = Date.parse('2026-11-21T14:00:00.000Z');
    expect(barShare(bars[0]!, before)).toBe(0.5);
    expect(barShare({ ...bars[0]!, usedPercent: 140 }, before)).toBe(0);
  });

  it('shows what is left: 100 % less the used share, at least 0 %, free again once the reset has passed', () => {
    const reset = Date.parse('2026-11-21T15:00:00.000Z');
    expect([0, 13, 82, 99.5, 100, 130].map((used) => freePercent(used, reset, reset - 1))).toEqual([
      100, 87, 18, 0.5, 0, 0,
    ]);
    expect(freePercent(100, reset, reset)).toBe(100);
    expect(freePercent(100, reset, reset + 1)).toBe(100);
    // an unknown reset never frees it
    expect(freePercent(100, null, reset + 1)).toBe(0);
  });

  it('orders windows 5 hours, week, week per model', () => {
    const windows = (names: string[]) => names.map((window) => ({ window }));
    expect(
      orderedWindows(windows(['weekly:b', 'weekly:a', 'seven_day', 'weekly:a', 'five_hour'])).map((w) => w.window),
    ).toEqual(['five_hour', 'seven_day', 'weekly:a', 'weekly:a', 'weekly:b']);
  });

  it('loads into the slice, refuses malformed answers, writes nothing after a sign-out', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/quotas', () => ({ quotas: [row()] }));
    expect(await loadQuotas(t.context)).toHaveLength(1);
    expect(t.store.getState().quotas.bars).toHaveLength(1);
    expect(t.store.getState().quotas.unreadableSince).toBeNull();
    // KOR-40: the subscription refused the read (a setup token): since when, a malformed marker counts as none
    t.client.on('GET /v1/me/quotas', () => ({ quotas: [], unreadable: { since: '2026-11-21T12:00:00.000Z' } }));
    await loadQuotas(t.context);
    expect(t.store.getState().quotas.unreadableSince).toBe(Date.parse('2026-11-21T12:00:00.000Z'));
    t.client.on('GET /v1/me/quotas', () => ({ quotas: [], unreadable: { since: 'never' } }));
    await loadQuotas(t.context);
    expect(t.store.getState().quotas.unreadableSince).toBeNull();
    t.client.on('GET /v1/me/quotas', () => ({ quotas: 'x' }));
    await expect(loadQuotas(t.context)).rejects.toBeInstanceOf(HubError);
    t.client.on('GET /v1/me/quotas', () => null);
    await expect(loadQuotas(t.context)).rejects.toBeInstanceOf(HubError);
    t.client.on('GET /v1/me/quotas', () => {
      t.store.reset();
      return { quotas: [] };
    });
    await loadQuotas(t.context);
    expect(t.store.getState().quotas.bars).toBeNull();
  });
});

const usage = (overrides: Partial<Record<keyof SessionUsage, unknown>> = {}): SessionUsage =>
  ({
    requests: 3,
    input_tokens: 1000,
    output_tokens: 200,
    cache_read_tokens: 50,
    cache_write_tokens: 25,
    thinking_tokens: 0,
    cost_micro_usd: 1300,
    cost_basis: 'provider',
    context_used_tokens: 30_000,
    context_window_tokens: 120_000,
    last_provider: 'DeepInfra',
    updated_at: '2026-11-21T12:00:00.000Z',
    ...overrides,
  }) as SessionUsage;

describe('usage', () => {
  it('checks counters', () => {
    expect(isSessionUsage(usage())).toBe(true);
    expect(isSessionUsage(usage({ last_provider: null }))).toBe(true);
    for (const broken of [
      usage({ input_tokens: -1 }),
      usage({ cost_basis: 'guess' }),
      usage({ last_provider: 3 }),
      usage({ updated_at: 'x' }),
      usage({ updated_at: 3 }),
      'x',
    ]) {
      expect(isSessionUsage(broken)).toBe(false);
    }
  });

  it('keeps the newest counter of each session', () => {
    const store = createStore();
    putUsage(store, 't1', 's1', usage());
    // an older counter does not replace a newer one
    putUsage(store, 't1', 's1', usage({ input_tokens: 1, updated_at: '2026-11-21T11:00:00.000Z' }));
    expect(store.getState().usage.bySession.s1!.usage.input_tokens).toBe(1000);
  });

  it('applies session frames with a counter', () => {
    const store = createStore();
    const handlers = frameHandlers();
    const session = { session_id: 's1', task_id: 't1' };
    applyFrame(store, 'session', { session, transition: null, usage: usage() }, 0, handlers);
    expect(store.getState().usage.bySession.s1!.task).toBe('t1');
    applyFrame(store, 'session', { session: { session_id: 's2' }, transition: null, usage: usage() }, 0, handlers);
    applyFrame(store, 'session', { session, transition: null }, 0, handlers);
    applyFrame(store, 'session', 'x', 0, handlers);
    applyFrame(store, 'session', { session: 'x', usage: usage() }, 0, handlers);
    expect(Object.keys(store.getState().usage.bySession)).toEqual(['s1']);
  });

  it('takes the counters of a task answer', () => {
    const store = createStore();
    putTaskUsage(store, 't1', [
      { session: { session_id: 's1', task_id: 't1' }, usage: usage(), transitions: [] },
      { session: { session_id: 's2', task_id: 't1' }, usage: null, transitions: [] },
      { session: { session_id: 's3', task_id: 'other' }, usage: usage(), transitions: [] },
      { session: 'x' },
      'junk',
    ]);
    expect(Object.keys(store.getState().usage.bySession)).toEqual(['s1']);
  });
});

const totals = (overrides: Record<string, unknown> = {}) => ({
  input_tokens: 13_000,
  output_tokens: 1000,
  cache_tokens: 400,
  value_micro_usd: 2_001_300,
  value_bases: ['provider', 'subscription_equivalent'],
  context_share: 0.25,
  updated_at: '2026-11-21T12:00:00.000Z',
  ...overrides,
});

describe('task totals of the usage strip', () => {
  it('reads the hub totals and refuses every malformed part', () => {
    expect(taskUsageOf(totals())).toEqual({
      inputTokens: 13_000,
      outputTokens: 1000,
      cacheTokens: 400,
      valueMicroUsd: 2_001_300,
      valueBases: ['provider', 'subscription_equivalent'],
      contextShare: 0.25,
      updatedAt: '2026-11-21T12:00:00.000Z',
    });
    expect(taskUsageOf(totals({ context_share: null, updated_at: null, value_bases: [] }))).toMatchObject({
      contextShare: null,
      updatedAt: null,
      valueBases: [],
    });
    for (const broken of [
      'x',
      totals({ input_tokens: -1 }),
      totals({ cache_tokens: 1.5 }),
      totals({ value_bases: 'provider' }),
      totals({ value_bases: ['charged'] }),
      totals({ context_share: -0.1 }),
      totals({ context_share: '25%' }),
      totals({ context_share: Number.POSITIVE_INFINITY }),
      totals({ updated_at: 'yesterday' }),
      totals({ updated_at: 3 }),
    ]) {
      expect(taskUsageOf(broken)).toBeNull();
    }
  });

  it('keeps the totals of the newest counter', () => {
    const store = createStore();
    const stored = () => store.getState().usage.byTask.t1;
    // before the first counter: replaced by any answer
    putTaskTotals(store, 't1', totals({ updated_at: null, value_bases: [] }));
    expect(stored()?.valueBases).toEqual([]);
    putTaskTotals(store, 't1', totals());
    expect(stored()?.inputTokens).toBe(13_000);
    // an older answer or one without a counter does not go back; a malformed one changes nothing
    putTaskTotals(store, 't1', totals({ input_tokens: 1, updated_at: '2026-11-21T11:00:00.000Z' }));
    putTaskTotals(store, 't1', totals({ input_tokens: 2, updated_at: null }));
    putTaskTotals(store, 't1', totals({ input_tokens: -1 }));
    expect(stored()?.inputTokens).toBe(13_000);
    putTaskTotals(store, 't1', totals({ input_tokens: 14_000, updated_at: '2026-11-21T12:00:10.000Z' }));
    expect(stored()?.inputTokens).toBe(14_000);
  });

  it('applies the totals of a session frame to its task', () => {
    const store = createStore();
    const handlers = frameHandlers();
    const session = { session_id: 's1', task_id: 't1' };
    applyFrame(store, 'session', { session, transition: null, usage: usage(), task_usage: totals() }, 0, handlers);
    expect(store.getState().usage.byTask.t1?.cacheTokens).toBe(400);
    // a frame of a state change carries none; one without a task changes nothing
    applyFrame(store, 'session', { session: { session_id: 's2', task_id: 't2' }, transition: null }, 0, handlers);
    applyFrame(store, 'session', { session: { session_id: 's3' }, task_usage: totals() }, 0, handlers);
    expect(Object.keys(store.getState().usage.byTask)).toEqual(['t1']);
  });
});
