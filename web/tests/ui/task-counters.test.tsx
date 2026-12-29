// U-WEB-ui-tasks (dashboard counters, ADR-108 section 1, HOME-TOTALS): `useTaskCounts` asks one organization's route
// for one organization and the hub's counters over every organization of the user but the ones not shown
// (`GET /v1/me/tasks/counts?exclude_org=…`) for several – it adds nothing up –, shows zero without an organization,
// drops an answer that arrives after the organizations changed, shows no figure of the organization or filter before
// while the next answer is open, stays pending without a request while more than
// `EXCLUDED_MAX` organizations are left out, and asks the hub for the workgroups a view chose (one by its
// organization's route, several by `GET /v1/me/tasks/counts?wg=…`; more than `WG_MAX`: pending).
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { EXCLUDED_MAX, NO_COUNTS, WG_MAX } from '../../src/core/tasks/counts';
import { useTaskCounts } from '../../src/ui/screens/tasks/TaskCounters';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const ANSWER = {
  by_status: { todo: 2, inProgress: 1, completed: 0 },
  by_urgency: { low: 0, normal: 2, high: 0, urgent: 1 },
  by_overview: { working: 1, waiting: 0, no_agent: 2 },
  by_situation: {
    answer: 0,
    person: 0,
    merge: 1,
    decision: 0,
    stuck: 0,
    paused: 0,
    pull: 0,
    result: 1,
    todo: 0,
    working: 1,
  },
  total: 3,
};

function wrapper(t: TaskWorld) {
  const app = appStandIn({ store: t.store, tasks: t.context });
  return ({ children }: { readonly children: ReactNode }) => (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>{children}</AppEnvProvider>
  );
}

const counted = (t: TaskWorld) => t.client.calls.filter((call) => call.target.includes('/tasks/counts'));

describe('useTaskCounts', () => {
  it('shows zero without an organization and asks nobody', async () => {
    const t = await taskWorld();
    const { result } = renderHook(() => useTaskCounts([], null, [], []), { wrapper: wrapper(t) });
    await waitFor(() => expect(result.current).toEqual({ counts: NO_COUNTS, failed: false }));
    expect(counted(t)).toEqual([]);
  });

  it('drops the answers of organizations no longer shown and shows the hub counters over several', async () => {
    const t = await taskWorld();
    const pending: { resolve: (value: unknown) => void; reject: (error: unknown) => void }[] = [];
    const later = () =>
      new Promise((resolve, reject) => {
        pending.push({ resolve, reject });
      });
    t.client.on('GET /v1/orgs/a/tasks/counts', later);
    t.client.on('GET /v1/orgs/b/tasks/counts', later);
    t.client.on('GET /v1/me/tasks/counts', () => ANSWER);
    const none: readonly string[] = [];
    const { result, rerender } = renderHook(({ orgs, excluded }) => useTaskCounts(orgs, null, [], [], excluded), {
      wrapper: wrapper(t),
      initialProps: { orgs: ['a'] as readonly string[], excluded: none },
    });
    await waitFor(() => expect(pending).toHaveLength(1));
    rerender({ orgs: ['b'], excluded: none });
    await waitFor(() => expect(pending).toHaveLength(2));
    rerender({ orgs: ['a', 'b'], excluded: none });
    await waitFor(() => expect(result.current.counts?.total).toBe(3));
    // an organization that is not shown (its log not verified) is left out of the hub's count
    rerender({ orgs: ['a', 'b'], excluded: ['c'] });
    await waitFor(() => expect(counted(t)).toHaveLength(4));
    expect(counted(t).map((call) => call.target)).toEqual([
      '/v1/orgs/a/tasks/counts',
      '/v1/orgs/b/tasks/counts',
      '/v1/me/tasks/counts',
      '/v1/me/tasks/counts?exclude_org=c',
    ]);
    // the late answers of the single organizations change nothing, neither a success nor a failure
    pending[0]!.resolve({ ...ANSWER, total: 1 });
    pending[1]!.reject(new HubError('unavailable', 503));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(result.current).toEqual({ counts: expect.objectContaining({ total: 3 }), failed: false });
  });

  it('shows no figure of the organization or filter before while the next answer is open, and keeps its own on a read again', async () => {
    const t = await taskWorld();
    const open: { target: string; resolve: (value: unknown) => void }[] = [];
    const later = (_body: unknown, target: string) => new Promise((resolve) => open.push({ target, resolve }));
    t.client.on('GET /v1/orgs/a/tasks/counts', later);
    t.client.on('GET /v1/orgs/b/tasks/counts', later);
    const { result, rerender } = renderHook(
      ({ org, filter, refresh }) => useTaskCounts([org], filter, [], [], [], refresh),
      { wrapper: wrapper(t), initialProps: { org: 'a', filter: null as string | null, refresh: '' } },
    );
    const answer = async (index: number, total: number) => {
      await waitFor(() => expect(open).toHaveLength(index + 1));
      open[index]!.resolve({ ...ANSWER, total });
      await waitFor(() => expect(result.current.counts?.total).toBe(total));
    };
    const pending = { counts: null, failed: false };
    await answer(0, 1);
    // the same question read again: its figures stay until the new ones are there
    rerender({ org: 'a', filter: null, refresh: 'again' });
    expect(result.current.counts?.total).toBe(1);
    await answer(1, 2);
    // the organization changes: at once no figure of the first one, until the second one answers
    rerender({ org: 'b', filter: null, refresh: 'again' });
    expect(result.current).toEqual(pending);
    await answer(2, 7);
    // another filter of the same organization
    rerender({ org: 'b', filter: 'mine=1', refresh: 'again' });
    expect(result.current).toEqual(pending);
    await answer(3, 4);
    expect(open.map((item) => item.target)).toEqual([
      '/v1/orgs/a/tasks/counts',
      '/v1/orgs/a/tasks/counts',
      '/v1/orgs/b/tasks/counts',
      '/v1/orgs/b/tasks/counts?mine=1',
    ]);
  });

  it('reads nothing while its tab is hidden and reads at once when it is shown (ADR-1191)', async () => {
    const visibility = (state: 'visible' | 'hidden') =>
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
    const t = await taskWorld();
    t.client.on('GET /v1/orgs/a/tasks/counts', () => ANSWER);
    visibility('hidden');
    try {
      const { result } = renderHook(() => useTaskCounts(['a'], null, [], []), { wrapper: wrapper(t) });
      await new Promise((resolve) => setTimeout(resolve, 10));
      expect(counted(t)).toEqual([]);
      visibility('visible');
      document.dispatchEvent(new Event('visibilitychange'));
      await waitFor(() => expect(result.current.counts?.total).toBe(3));
      expect(counted(t)).toHaveLength(1);
    } finally {
      visibility('visible');
    }
  });

  it('keeps the counters pending while more than 100 organizations are unverified, then asks once', async () => {
    const t = await taskWorld();
    t.client.on('GET /v1/me/tasks/counts', () => ANSWER);
    // 2 logs verified, 101 not: one address cannot leave them all out (the hub refuses more than EXCLUDED_MAX)
    const unverified = Array.from({ length: EXCLUDED_MAX + 1 }, (_, index) => `x${index}`);
    const { result, rerender } = renderHook(({ excluded }) => useTaskCounts(['a', 'b'], null, [], [], excluded), {
      wrapper: wrapper(t),
      initialProps: { excluded: unverified as readonly string[] },
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(counted(t)).toEqual([]);
    expect(result.current).toEqual({ counts: null, failed: false });
    // one more log verified: 100 left out fit, one request
    rerender({ excluded: unverified.slice(1) });
    await waitFor(() => expect(result.current.counts?.total).toBe(3));
    expect(counted(t)).toHaveLength(1);
    expect(counted(t)[0]!.target.split('exclude_org=')).toHaveLength(EXCLUDED_MAX + 1);
    expect(result.current.failed).toBe(false);
  });

  it('asks the hub for the workgroups a view chose and waits while more than 100 are chosen', async () => {
    const t = await taskWorld();
    t.client.on('GET /v1/orgs/a/tasks/counts', () => ({ ...ANSWER, total: 1 }));
    t.client.on('GET /v1/me/tasks/counts', () => ANSWER);
    const many = Array.from({ length: WG_MAX + 1 }, (_, index) => ({ org: 'a', wg: `w${index}` }));
    const { result, rerender } = renderHook(
      ({ orgs, picked }) => useTaskCounts(orgs, 'status=todo', picked, ['w1', 'w2'], ['c']),
      { wrapper: wrapper(t), initialProps: { orgs: ['a'] as readonly string[], picked: [{ org: 'a', wg: 'w1' }] } },
    );
    await waitFor(() => expect(result.current.counts?.total).toBe(1));
    // two workgroups of two organizations: one count of the hub, no organization left out
    rerender({
      orgs: ['a', 'b'],
      picked: [
        { org: 'a', wg: 'w1' },
        { org: 'b', wg: 'w2' },
      ],
    });
    await waitFor(() => expect(result.current.counts?.total).toBe(3));
    rerender({ orgs: ['a'], picked: many });
    await waitFor(() => expect(result.current).toEqual({ counts: null, failed: false }));
    expect(counted(t).map((call) => call.target)).toEqual([
      '/v1/orgs/a/tasks/counts?status=todo&wg=w1',
      '/v1/me/tasks/counts?status=todo&wg=w1&wg=w2',
    ]);
  });
});
