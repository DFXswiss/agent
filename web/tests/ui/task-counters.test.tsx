// U-WEB-ui-tasks (dashboard counters, ADR-108 section 1, HOME-TOTALS): `useTaskCounts` asks one organization's route
// for one organization and the hub's counters over exactly the shown organizations (`GET /v1/me/tasks/counts?org=…`)
// for several – it adds nothing up –, shows zero without an organization, and drops an answer that arrives after the
// organizations changed.
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { NO_COUNTS } from '../../src/core/tasks/counts';
import { useTaskCounts } from '../../src/ui/screens/tasks/TaskCounters';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { type TaskWorld, taskWorld } from '../core/tasks/world';

const ANSWER = {
  by_status: { todo: 2, inProgress: 1, completed: 0 },
  by_urgency: { low: 0, normal: 2, high: 0, urgent: 1 },
  by_overview: { working: 1, waiting: 0, no_agent: 2 },
  by_situation: { answer: 0, person: 0, merge: 1, decision: 0, stuck: 0, paused: 0, result: 1, todo: 0, working: 1 },
  total: 3,
};

function wrapper(t: TaskWorld) {
  const app = { store: t.store, tasks: t.context } as never;
  return ({ children }: { readonly children: ReactNode }) => (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>{children}</AppEnvProvider>
  );
}

const counted = (t: TaskWorld) => t.client.calls.filter((call) => call.target.includes('/tasks/counts'));

describe('useTaskCounts', () => {
  it('shows zero without an organization and asks nobody', async () => {
    const t = await taskWorld();
    const { result } = renderHook(() => useTaskCounts([], null, null, []), { wrapper: wrapper(t) });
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
    const { result, rerender } = renderHook(({ orgs }) => useTaskCounts(orgs, null, null, []), {
      wrapper: wrapper(t),
      initialProps: { orgs: ['a'] as readonly string[] },
    });
    await waitFor(() => expect(pending).toHaveLength(1));
    rerender({ orgs: ['b'] });
    await waitFor(() => expect(pending).toHaveLength(2));
    rerender({ orgs: ['a', 'b'] });
    await waitFor(() => expect(result.current.counts?.total).toBe(3));
    expect(counted(t).map((call) => call.target)).toEqual([
      '/v1/orgs/a/tasks/counts',
      '/v1/orgs/b/tasks/counts',
      '/v1/me/tasks/counts?org=a&org=b',
    ]);
    // the late answers of the single organizations change nothing, neither a success nor a failure
    pending[0]!.resolve({ ...ANSWER, total: 1 });
    pending[1]!.reject(new HubError('unavailable', 503));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(result.current).toEqual({ counts: expect.objectContaining({ total: 3 }), failed: false });
  });
});
