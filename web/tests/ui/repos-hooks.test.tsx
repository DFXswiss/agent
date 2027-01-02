// U-WEB-ui-repos-hooks (ADR-1137 section 7, KONZEPT E-105): one read of a filter runs at a time, to its end, and
// its answer is shown; the frames `pulls` that come meanwhile are one more read after it, so frames faster than the hub's
// answers keep nothing from the page. The answer for another filter than the one shown is dropped, and the pull requests
// page on with `next`. The reads are controlled promises here, and each is settled explicitly.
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

/** More frames than the answers below: each comes while a read runs. */
const FRAMES = [1, 2, 3];

describe('the read of the summary', () => {
  it('shows every answer while frames come faster than the hub answers, and reads once more after the last', async () => {
    summaries.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => useSummary(t.org), { wrapper: wrapper(t) });
    for (const turn of FRAMES) {
      for (let frame = 0; frame < 3; frame += 1) act(() => frames.pulls(t.store, { org_id: t.org }));
      expect(summaries).toHaveLength(turn); // the one that runs: no second one beside it
      const summary = { ...EMPTY, blocked: turn };
      await settle(() => summaries[turn - 1]!.resolve(summary));
      expect(result.current.status).toMatchObject({ kind: 'ready', summary });
    }
    expect(summaries).toHaveLength(FRAMES.length + 1);
    await settle(() => summaries[FRAMES.length]!.resolve(EMPTY));
    expect(result.current.status).toMatchObject({ kind: 'ready', summary: EMPTY });
    expect(summaries).toHaveLength(FRAMES.length + 1); // no frame since: nothing more to read
  });

  it('reads once more after a read that failed while a frame came', async () => {
    summaries.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => useSummary(t.org), { wrapper: wrapper(t) });
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await settle(() => summaries[0]!.reject(new Error('unavailable')));
    expect(result.current.status).toMatchObject({ kind: 'error' });
    await settle(() => summaries[1]!.resolve(EMPTY));
    expect(result.current.status).toMatchObject({ kind: 'ready', summary: EMPTY });
  });

  it.each([
    ['a success', (read: Read<RepoSummary>) => read.resolve(OLDER)],
    ['a failure', (read: Read<RepoSummary>) => read.reject(new Error('unavailable'))],
  ])('reads another filter at once and drops %s of the one before', async (_name, finish) => {
    summaries.length = 0;
    const t = await taskWorld();
    const { result, rerender, unmount } = renderHook(({ repo }) => useSummary(t.org, { repo }), {
      wrapper: wrapper(t),
      initialProps: { repo: 'a/b' },
    });
    rerender({ repo: 'a/c' });
    expect(summaries).toHaveLength(2);
    await settle(() => summaries[1]!.resolve(EMPTY));
    expect(result.current.status).toMatchObject({ kind: 'ready', summary: EMPTY });
    await settle(() => finish(summaries[0]!));
    expect(result.current.status).toMatchObject({ kind: 'ready', summary: EMPTY });
    act(() => frames.pulls(t.store, { org_id: t.org }));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    unmount();
    await settle(() => summaries[2]!.resolve(OLDER));
    expect(summaries).toHaveLength(3); // the page is left: what was still to read is not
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

  it('shows every answer while frames come faster than the hub answers, and reads once more after the last', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b' }), { wrapper: wrapper(t) });
    for (const turn of FRAMES) {
      for (let frame = 0; frame < 3; frame += 1) act(() => frames.pulls(t.store, { org_id: t.org }));
      expect(pages).toHaveLength(turn);
      await settle(() => pages[turn - 1]!.resolve({ pulls: [pull(turn)], next: null, total: null }));
      expect(result.current.status).toMatchObject({ kind: 'ready', pulls: [pull(turn)] });
    }
    await settle(() => pages[FRAMES.length]!.resolve({ pulls: [pull(9)], next: null, total: null }));
    expect(result.current.status).toMatchObject({ kind: 'ready', pulls: [pull(9)] });
    expect(pages).toHaveLength(FRAMES.length + 1);
  });

  it('shows the next page although a frame came while it was read, and then reads the list again', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b', limit: 2 }), { wrapper: wrapper(t) });
    await settle(() => pages[0]!.resolve({ pulls: [pull(4), pull(3)], next: 'p3', total: null }));
    act(() => result.current.loadMore());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(pages).toHaveLength(2);
    // the third moved down meanwhile: it is on both pages and stands in the list once
    await settle(() => pages[1]!.resolve({ pulls: [pull(3), pull(2)], next: 'p2', total: null }));
    expect(result.current.status).toMatchObject({ pulls: [pull(4), pull(3), pull(2)], next: 'p2', more: false });
    expect(pages[2]!.query).not.toHaveProperty('after');
    await settle(() => pages[2]!.resolve({ pulls: [pull(5), pull(4)], next: 'p4', total: null }));
    await settle(() => pages[3]!.resolve({ pulls: [pull(3), pull(2)], next: null, total: null }));
    expect(result.current.status).toMatchObject({ pulls: [pull(5), pull(4), pull(3), pull(2)], next: null });
  });

  it('reads the next page asked for while the list is read right after it, before the frames that came', async () => {
    pages.length = 0;
    const t = await taskWorld();
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b' }), { wrapper: wrapper(t) });
    await settle(() => pages[0]!.resolve({ pulls: [pull(1)], next: 'p1', total: null }));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    act(() => result.current.loadMore());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(pages).toHaveLength(2);
    expect(result.current.status).toMatchObject({ pulls: [pull(1)], more: true });
    await settle(() => pages[1]!.resolve({ pulls: [pull(8)], next: 'p8', total: null }));
    expect(result.current.status).toMatchObject({ pulls: [pull(8)], more: true });
    expect(pages[2]!.query).toMatchObject({ after: 'p8' });
    await settle(() => pages[2]!.resolve({ pulls: [pull(7)], next: null, total: null }));
    expect(result.current.status).toMatchObject({ pulls: [pull(8), pull(7)], next: null, more: false });
    expect(pages[3]!.query).not.toHaveProperty('after');
  });

  it('asks for no further page where the list read meanwhile has none, or its read failed', async () => {
    for (const answer of ['the end', 'a failure']) {
      pages.length = 0;
      const t = await taskWorld();
      const { result, unmount } = renderHook(() => usePulls(t.org, { repo: 'a/b' }), { wrapper: wrapper(t) });
      await settle(() => pages[0]!.resolve({ pulls: [pull(1)], next: 'p1', total: null }));
      act(() => frames.pulls(t.store, { org_id: t.org }));
      act(() => result.current.loadMore());
      await settle(() =>
        answer === 'the end'
          ? pages[1]!.resolve({ pulls: [pull(1)], next: null, total: null })
          : pages[1]!.reject(new Error('unavailable')),
      );
      expect(result.current.status).toMatchObject(answer === 'the end' ? { more: false } : { kind: 'error' });
      expect(pages).toHaveLength(2);
      if (answer === 'a failure') {
        act(() => result.current.reload());
        expect(result.current.status).toEqual({ kind: 'loading' });
        await settle(() => pages[2]!.resolve({ pulls: [pull(2)], next: null, total: null }));
        expect(result.current.status).toMatchObject({ kind: 'ready', pulls: [pull(2)] });
      }
      unmount();
    }
  });

  it.each([
    ['a success', (read: Read<PullPage>) => read.resolve({ pulls: [pull(2)], next: null, total: null })],
    ['a failure', (read: Read<PullPage>) => read.reject(new Error('late'))],
  ])('reads another filter at once and drops %s of the next page and of the list before', async (_name, finish) => {
    pages.length = 0;
    const t = await taskWorld();
    const { result, rerender } = renderHook(({ cls }) => usePulls(t.org, { repo: 'a/b', cls }), {
      wrapper: wrapper(t),
      initialProps: { cls: 'draft' },
    });
    await settle(() => pages[0]!.resolve({ pulls: [pull(1)], next: 'p1', total: null }));
    const before = result.current.loadMore;
    act(() => before());
    rerender({ cls: 'red' });
    expect(result.current.status).toEqual({ kind: 'loading' });
    act(() => before()); // of the list that is gone
    expect(pages).toHaveLength(3);
    rerender({ cls: 'waiting' });
    expect(pages).toHaveLength(4);
    await settle(() => pages[3]!.resolve({ pulls: [pull(9)], next: null, total: null }));
    await settle(() => finish(pages[1]!));
    await settle(() => finish(pages[2]!));
    expect(result.current.status).toMatchObject({ kind: 'ready', pulls: [pull(9)], more: false, failed: false });
  });
});
