// U-WEB-ui-repos-hooks (ADR-1137 section 7): the reads of the repository overview drop the answer of a read that a
// newer one replaced - a success as well as a failure - and the pull requests page on with `next` and starts over on a
// frame `pulls`: the reads are controlled promises here, and each is settled explicitly before the state is looked at.
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { PullPage, RepoPull, RepoSummary } from '../../src/core/repos/overview';
import { frames } from '../../src/core/store/slices/repos';
import { usePulls, useSummary } from '../../src/ui/screens/repos/hooks';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

interface Read<T> {
  readonly query: unknown;
  readonly resolve: (value: T) => void;
  readonly reject: (failure: unknown) => void;
}

const summaries: Read<RepoSummary>[] = [];
const pages: Read<PullPage>[] = [];

vi.mock('../../src/core/repos/overview', () => ({
  PULL_PAGE: 50,
  loadSummary: () =>
    new Promise<RepoSummary>((resolve, reject) => {
      summaries.push({ query: null, resolve, reject });
    }),
  loadPulls: (_context: unknown, _org: string, query: unknown) =>
    new Promise<PullPage>((resolve, reject) => {
      pages.push({ query, resolve, reject });
    }),
}));

const EMPTY: RepoSummary = {
  repos: [],
  total: null,
  totals: {} as RepoSummary['totals'],
  blocked: 0,
  blockedNames: [],
  reader: null,
  ignored: 0,
};
const OLDER: RepoSummary = { ...EMPTY, blocked: 7 };
const pull = (number: number) => ({ id: `p${number}`, number }) as unknown as RepoPull;

function wrapper(t: TaskWorld) {
  const app = appStandIn({ store: t.store, tasks: t.context });
  return ({ children }: { children: ReactNode }) => (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>{children}</AppEnvProvider>
  );
}

async function settle(work: () => void) {
  await act(async () => {
    work();
    for (let turn = 0; turn < 5; turn += 1) await Promise.resolve();
  });
}

describe('the read of the summary', () => {
  it.each([
    ['a success', (read: Read<RepoSummary>) => read.resolve(OLDER)],
    ['a failure', (read: Read<RepoSummary>) => read.reject(new Error('unavailable'))],
  ])('drops %s of a read that a newer one replaced', async (_name, finish) => {
    summaries.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => useSummary(t.org), { wrapper: wrapper(t) });
    expect(summaries).toHaveLength(1);
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(summaries).toHaveLength(2);
    await settle(() => summaries[1]!.resolve(EMPTY));
    expect(result.current.status).toEqual({ kind: 'ready', summary: EMPTY, narrowed: false });
    await settle(() => finish(summaries[0]!));
    expect(result.current.status).toEqual({ kind: 'ready', summary: EMPTY, narrowed: false });
  });
});

describe('the read of the pull requests', () => {
  it('pages on after `next`, starts over on a frame and drops a page of the replaced read', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b', cls: 'draft' }), { wrapper: wrapper(t) });
    expect(result.current.status).toEqual({ kind: 'loading' });
    await settle(() => pages[0]!.resolve({ pulls: [pull(1)], next: 'p1', total: null }));
    expect(result.current.status).toEqual({
      kind: 'ready',
      pulls: [pull(1)],
      next: 'p1',
      total: null,
      more: false,
      failed: false,
    });
    act(() => result.current.loadMore());
    expect(result.current.status).toMatchObject({ more: true });
    // a second request while one runs reads nothing
    act(() => result.current.loadMore());
    expect(pages).toHaveLength(2);
    expect(pages[1]!.query).toMatchObject({ repo: 'a/b', cls: 'draft', after: 'p1' });
    await settle(() => pages[1]!.resolve({ pulls: [pull(2)], next: null, total: null }));
    expect(result.current.status).toEqual({
      kind: 'ready',
      pulls: [pull(1), pull(2)],
      next: null,
      total: null,
      more: false,
      failed: false,
    });
    act(() => result.current.loadMore());
    expect(pages).toHaveLength(2);
    // a frame reads the first page again
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(pages).toHaveLength(3);
    expect(pages[2]!.query).not.toHaveProperty('after', 'p1');
    expect(pages.map((page) => (page.query as { limit?: number }).limit)).toEqual([50, 50, 50]);
    await settle(() => pages[2]!.reject(new Error('unavailable')));
    expect(result.current.status).toMatchObject({ kind: 'error' });
  });

  it('reads the pages the list holds on a frame and shows them at once, and one page for another filter', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const many = (from: number, count: number) => Array.from({ length: count }, (_, index) => pull(from + index));
    const { result, rerender } = renderHook(({ cls }) => usePulls(t.org, { repo: 'a/b', cls }), {
      wrapper: wrapper(t),
      initialProps: { cls: 'draft' },
    });
    await settle(() => pages[0]!.resolve({ pulls: many(1, 50), next: 'p50', total: null }));
    act(() => result.current.loadMore());
    await settle(() => pages[1]!.resolve({ pulls: many(51, 50), next: 'p100', total: null }));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(pages[2]!.query).toMatchObject({ limit: 50 });
    expect(pages[2]!.query).not.toHaveProperty('after');
    await settle(() => pages[2]!.resolve({ pulls: many(1, 50), next: 'p50', total: null }));
    // the first page alone is not shown: the reader keeps the place until the second is there
    expect(result.current.status).toMatchObject({ next: 'p100' });
    expect(pages[3]!.query).toMatchObject({ after: 'p50', limit: 50 });
    await settle(() => pages[3]!.resolve({ pulls: many(51, 49), next: null, total: null }));
    expect(result.current.status).toMatchObject({ next: null });
    expect((result.current.status as { pulls: readonly RepoPull[] }).pulls).toHaveLength(99);
    rerender({ cls: 'red' });
    expect(pages[4]!.query).toMatchObject({ cls: 'red', limit: 50 });
  });

  it('asks for the number of all of them with the first page only', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b', limit: 10, total: true }), {
      wrapper: wrapper(t),
    });
    expect(pages[0]!.query).toMatchObject({ limit: 10, total: true });
    await settle(() => pages[0]!.resolve({ pulls: [pull(1)], next: 'p1', total: 12 }));
    expect(result.current.status).toMatchObject({ total: 12 });
    act(() => result.current.loadMore());
    expect(pages[1]!.query).not.toHaveProperty('total');
    await settle(() => pages[1]!.resolve({ pulls: [pull(2)], next: null, total: null }));
    expect(result.current.status).toMatchObject({ total: 12 });
  });

  it('keeps the pull requests when a further page fails, and reads that page again on request', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b' }), { wrapper: wrapper(t) });
    await settle(() => pages[0]!.resolve({ pulls: [pull(1)], next: 'p1', total: null }));
    act(() => result.current.loadMore());
    await settle(() => pages[1]!.reject(new Error('unavailable')));
    expect(result.current.status).toEqual({
      kind: 'ready',
      pulls: [pull(1)],
      next: 'p1',
      total: null,
      more: false,
      failed: true,
    });
    act(() => result.current.loadMore());
    expect(result.current.status).toMatchObject({ more: true, failed: false });
    expect(pages[2]!.query).toMatchObject({ after: 'p1' });
    await settle(() => pages[2]!.resolve({ pulls: [pull(2)], next: null, total: null }));
    expect(result.current.status).toMatchObject({ pulls: [pull(1), pull(2)], failed: false });
  });

  it('drops the next page when a frame replaced the read', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b' }), { wrapper: wrapper(t) });
    await settle(() => pages[0]!.resolve({ pulls: [pull(1)], next: 'p1', total: null }));
    act(() => result.current.loadMore());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await settle(() => pages[2]!.resolve({ pulls: [pull(9)], next: null, total: null }));
    await settle(() => pages[1]!.resolve({ pulls: [pull(2)], next: null, total: null }));
    expect(result.current.status).toEqual({
      kind: 'ready',
      pulls: [pull(9)],
      next: null,
      total: null,
      more: false,
      failed: false,
    });
    await settle(() => pages[1]!.reject(new Error('late')));
    expect(result.current.status).toMatchObject({ kind: 'ready' });
  });
});
