// Answers and events out of form at the edges of the client's core that no test of their topic reaches: the open pull
// requests of a repository (`core/repos/openCounts.ts`), the counters while the hub counts (`core/tasks/counts.ts`),
// the fields that follow a capture (`core/work/capture.ts`), rules read twice (`core/work/automation.ts`) and the key
// of a topic (`core/work/topic-settings.ts`).
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { loadOpenList } from '../../src/core/repos/openCounts';
import { putEvents } from '../../src/core/store/slices/events';
import { COUNTING, countingOfError, throwIfCounting } from '../../src/core/tasks/counts';
import { oneRowPerRule, type Rule } from '../../src/core/work/automation';
import { captureFields } from '../../src/core/work/capture';
import { TOPIC_KEY_KIND } from '../../src/core/work/names';
import { prefixHolders } from '../../src/core/work/topic-settings';
import { putVerified } from './records/fixtures';
import { taskWorld } from './tasks/world';

describe('the open pull requests of a repository', () => {
  const pull = {
    number: 7,
    title: 'Fix a typo',
    author: null,
    draft: false,
    base: 'develop',
    release: false,
    created_at: null,
    updated_at: null,
    ignored: false,
  };
  const list = (changes: Record<string, unknown> = {}) => ({
    repo: 'example-org/example-repo',
    open: 1,
    pulls: [pull],
    more: false,
    next: null,
    ...changes,
  });

  it('names a next page only while there is more, and refuses every answer of another form', async () => {
    const t = await taskWorld();
    const route = `GET /v1/orgs/${t.org}/pulls/open-list`;
    const load = () => loadOpenList(t.context, t.org, 'example-org/example-repo', null);
    t.client.on(route, () => list({ open: null, next: 7 }));
    expect(await load()).toMatchObject({ open: null, next: null, pulls: [{ number: 7, author: null }] });
    t.client.on(route, () => list({ more: true, next: 7 }));
    expect((await load()).next).toBe(7);
    for (const answer of [
      null,
      list({ repo: 7 }),
      list({ open: -1 }),
      list({ pulls: null }),
      list({ more: 'yes' }),
      list({ next: 'last' }),
      list({ pulls: [null] }),
      list({ pulls: [{ ...pull, title: 7 }] }),
    ]) {
      t.client.on(route, () => answer);
      await expect(load()).rejects.toMatchObject({ code: 'response_invalid' });
    }
  });
});

describe('the counters while the hub counts', () => {
  const codeOf = (body: unknown): string | null => {
    try {
      throwIfCounting(body);
    } catch (error) {
      return (error as HubError).code;
    }
    return null;
  };

  it('are named as such only with a reason the client knows', () => {
    expect(codeOf(null)).toBeNull();
    expect(codeOf({ counting: { reason: 'building' } })).toBe(COUNTING);
    expect(codeOf({ counting: 'building' })).toBe('unavailable');
    expect(codeOf({ counting: { reason: 'other' } })).toBe('unavailable');
    expect(countingOfError(new HubError(COUNTING, 200, { reason: 'marked' }))).toBe('marked');
    expect(countingOfError(new HubError(COUNTING, 200, { reason: 'other' }))).toBeNull();
    expect(countingOfError(new HubError(COUNTING, 200))).toBeNull();
    expect(countingOfError(new HubError('unavailable', 503))).toBeNull();
    expect(countingOfError(new Error('offline'))).toBeNull();
  });
});

describe('the fields that follow a capture', () => {
  it('name each day only where the form names it', () => {
    const task = { issue_type: 'task', type_id: null } as Parameters<typeof captureFields>[0];
    expect(captureFields(task, null)).toEqual({});
    expect(captureFields(task, null, { start: '2026-12-01', due: null })).toEqual({ start_date: '2026-12-01' });
    expect(captureFields(task, null, { start: null, due: '2026-12-31' })).toEqual({ due_date: '2026-12-31' });
  });
});

describe('a rule read twice', () => {
  it('is one row: its archived one wherever it stands, at the place of the first', () => {
    const rule = (id: string, state: Rule['state'], version: number) => ({ id, state, version }) as unknown as Rule;
    const rows = (...rules: Rule[]) =>
      oneRowPerRule(rules).map((item) => [item.id, item.state, (item as unknown as { version: number }).version]);
    expect(rows(rule('a', 'enabled', 1), rule('b', 'disabled', 1), rule('a', 'archived', 2))).toEqual([
      ['a', 'archived', 2],
      ['b', 'disabled', 1],
    ]);
    expect(rows(rule('a', 'archived', 2), rule('a', 'enabled', 1))).toEqual([['a', 'archived', 2]]);
    expect(rows(rule('a', 'archived', 2), rule('a', 'archived', 3))).toEqual([['a', 'archived', 2]]);
    expect(rows(rule('a', 'enabled', 1), rule('a', 'disabled', 2))).toEqual([['a', 'enabled', 1]]);
  });
});

describe('the key of a topic', () => {
  it('is taken from the checked header, and an event that names no topic sets none', async () => {
    const t = await taskWorld();
    const topic = '0190f000-0000-7000-8000-0000000c0002';
    const named = putVerified(t, TOPIC_KEY_KIND, { ref: topic }, { key: 'PAY', former_keys: [] }, t.org);
    const nameless = putVerified(t, TOPIC_KEY_KIND, {}, { key: 'PAY', former_keys: [] }, t.org);
    putEvents(t.store, t.org, [
      { ...named, event: null },
      { ...nameless, event: null, header: { ...nameless.header!, ref: 7 } },
    ]);
    expect(prefixHolders(t.store.getState().events[t.org], 'another topic', 'PAY')).toEqual([topic]);
  });
});
