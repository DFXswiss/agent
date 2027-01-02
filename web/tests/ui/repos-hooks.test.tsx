// U-WEB-ui-repos-hooks (ADR-1137 section 7, KONZEPT E-105): one read of a filter runs at a time, to its end, and
// its answer is shown; the frames `pulls` that come meanwhile are one more read after it, so frames faster than the hub's
// answers keep nothing from the page. The answer for another filter than the one shown is dropped, and the pull requests
// page on with `next`. The reads are controlled promises here, and each is settled explicitly.
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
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
/** A hub that answers each page by itself, where a test has one. */
let serve: ((read: Read<PullPage>) => void) | null = null;

vi.mock('../../src/core/repos/overview', () => ({
  PULL_PAGE: 50,
  loadSummary: () =>
    new Promise<RepoSummary>((resolve, reject) => {
      summaries.push({ query: null, resolve, reject });
    }),
  loadPulls: (_context: unknown, _org: string, query: unknown) =>
    new Promise<PullPage>((resolve, reject) => {
      const read = { query, resolve, reject };
      pages.push(read);
      serve?.(read);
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
/** `count` pull requests from `from` down, in the order of the hub. */
const many = (from: number, count: number): readonly RepoPull[] =>
  Array.from({ length: count }, (_, index) => pull(from - index));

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
    const { result, rerender } = renderHook(({ cls }) => usePulls(t.org, { repo: 'a/b', cls }), {
      wrapper: wrapper(t),
      initialProps: { cls: 'draft' },
    });
    await settle(() => pages[0]!.resolve({ pulls: many(150, 50), next: 'p101', total: null }));
    act(() => result.current.loadMore());
    await settle(() => pages[1]!.resolve({ pulls: many(100, 50), next: 'p51', total: null }));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(pages[2]!.query).toMatchObject({ limit: 50 });
    expect(pages[2]!.query).not.toHaveProperty('after');
    // what follows is asked for with the first page, each read with ten rows of the one before
    expect(pages[3]!.query).toMatchObject({ after: 'p111', limit: 50 });
    expect(pages[4]!.query).toMatchObject({ after: 'p71', limit: 50 });
    await settle(() => pages[2]!.resolve({ pulls: many(150, 50), next: 'p101', total: null }));
    await settle(() => pages[3]!.resolve({ pulls: many(110, 50), next: 'p61', total: null }));
    // the first rows alone are not shown: the reader keeps the place until the last are there
    expect(result.current.status).toMatchObject({ next: 'p51' });
    await settle(() => pages[4]!.resolve({ pulls: many(70, 19), next: null, total: null }));
    expect(pages).toHaveLength(5);
    expect(result.current.status).toMatchObject({ pulls: many(150, 99), next: null });
    rerender({ cls: 'red' });
    expect(pages[5]!.query).toMatchObject({ cls: 'red', limit: 50 });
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
    // one read holds both short pages; the fifth is new, and the list stays as long as its two pages
    expect(pages[2]!.query).toMatchObject({ limit: 50 });
    await settle(() =>
      pages[2]!.resolve({ pulls: [pull(5), pull(4), pull(3), pull(2), pull(1)], next: null, total: null }),
    );
    expect(pages).toHaveLength(3);
    expect(result.current.status).toMatchObject({ pulls: [pull(5), pull(4), pull(3), pull(2)], next: 'p2' });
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

describe('a list of several pages on a hub that answers each read after 300 ms', () => {
  const ANSWER_MS = 300;
  afterEach(() => {
    serve = null;
    vi.useRealTimers();
  });

  /** The list with `loaded` pages: each answer is what the hub held when it was asked. */
  async function list(loaded: number) {
    pages.length = 0;
    const hub = { rows: many(1000, 400), running: 0, most: 0 };
    const t = await taskWorld();
    vi.useFakeTimers();
    serve = (read) => {
      const { after, limit = 1000 } = read.query as { after?: string; limit?: number };
      hub.running += 1;
      hub.most = Math.max(hub.most, hub.running);
      const from = after === undefined ? Infinity : Number(after.slice(1));
      const below = hub.rows.filter((row) => row.number < from);
      const pulls = below.slice(0, limit);
      const next = below.length > limit ? pulls.at(-1)!.id : null;
      setTimeout(() => {
        hub.running -= 1;
        read.resolve({ pulls, next, total: null });
      }, ANSWER_MS);
    };
    const { result } = renderHook(() => usePulls(t.org, { repo: 'a/b' }), { wrapper: wrapper(t) });
    const pass = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    await pass(ANSWER_MS);
    for (let page = 1; page < loaded; page += 1) {
      act(() => result.current.loadMore());
      await pass(ANSWER_MS);
    }
    const shown = () => (result.current.status as { pulls: readonly RepoPull[] }).pulls;
    expect(shown()).toHaveLength(loaded * 50);
    return {
      hub,
      pass,
      shown,
      frame: () => act(() => frames.pulls(t.store, { org_id: t.org })),
      /** The hub stores that `kind` holds the pull request `number`. */
      hold: (number: number, kind: string) => {
        hub.rows = hub.rows.map((row) =>
          row.number === number ? ({ ...row, mergeHold: { kind } } as unknown as RepoPull) : row,
        );
      },
      held: (number: number) => shown().find((row) => row.number === number)?.mergeHold?.kind,
    };
  }

  it.each([
    [2, 1000],
    [2, 901],
    [4, 1000],
    [4, 801],
  ])(
    'shows within a second, with %i pages, a changed hold of #%i that a running read missed',
    async (loaded, number) => {
      const t = await list(loaded);
      t.frame();
      await t.pass(1); // the hub took its answer to the first page
      t.hold(number, 'conflict');
      t.frame();
      await t.pass(998);
      expect(t.held(number)).toBe('conflict');
      expect(t.shown()).toEqual(t.hub.rows.slice(0, loaded * 50));
    },
  );

  /** What changes the list of a class: a pull request leaves it, comes into it, or very many come at once. */
  const leaves = (rows: readonly RepoPull[]) => rows.filter((row) => row.number !== 990);
  const enters = (rows: readonly RepoPull[]) => [...rows, pull(990)].sort((a, b) => b.number - a.number);
  const floods = (rows: readonly RepoPull[]) => [...many(1300, 300), ...rows];
  type Change = (rows: readonly RepoPull[]) => readonly RepoPull[];

  // Each change comes right after the hub took its answer to the read before, and that read has a change to show as well.
  it.each<[string, number, Change, Change, number]>([
    ['enters a class', 2, leaves, enters, 2],
    ['enters a class', 4, leaves, enters, 2],
    ['leaves a class', 2, (rows) => [pull(1001), ...rows], leaves, 2],
    ['leaves a class', 4, (rows) => [pull(1001), ...rows], leaves, 2],
    ['leaves a class after very many came', 2, floods, leaves, 3],
    ['is one of very many that came', 2, leaves, floods, 3],
    ['is one of very many that came', 4, leaves, floods, 3],
  ])(
    'shows within a second a pull request a running read missed that %s, with %i pages',
    async (_name, loaded, before, change, answers) => {
      const t = await list(loaded);
      t.hub.rows = before(t.hub.rows);
      t.frame();
      await t.pass(1);
      t.hub.rows = change(t.hub.rows);
      t.frame();
      await t.pass(answers * ANSWER_MS);
      expect(answers * ANSWER_MS).toBeLessThan(1000);
      expect(t.shown()).toEqual(t.hub.rows.slice(0, loaded * 50));
    },
  );

  it.each([2, 3, 7])('asks for at most three reads at once, with %i pages', async (loaded) => {
    const t = await list(loaded);
    t.hub.rows = floods(t.hub.rows);
    const before = pages.length;
    t.frame();
    await t.pass(2 * ANSWER_MS);
    expect(t.shown()).toEqual(t.hub.rows.slice(0, loaded * 50));
    expect(t.hub.most).toBe(3);
    expect(pages.length - before).toBe(4); // and one for what came between them, however much
  });

  it('shows every change within a second while frames come faster than the hub answers', async () => {
    const t = await list(2);
    for (let turn = 0; turn < 6; turn += 1) {
      const number = turn % 2 === 0 ? 1000 : 901;
      t.hold(number, `turn ${turn}`);
      for (let tenth = 0; tenth < 9; tenth += 1) {
        t.frame();
        await t.pass(100);
      }
      expect(t.held(number)).toBe(`turn ${turn}`);
      expect(t.shown()).toHaveLength(100);
    }
  });

  it.each<[string, (rows: readonly RepoPull[]) => readonly RepoPull[]]>([
    ['one was opened', (rows) => [pull(1001), ...rows]],
    ['more were opened than a page holds', (rows) => [...many(1060, 60), ...rows]],
    ['one of the first page was closed', (rows) => rows.filter((row) => row.number !== 990)],
    ['the last one of a page was closed', (rows) => rows.filter((row) => row.number !== 951)],
    ['a whole page was closed', (rows) => rows.slice(50)],
    ['more were closed than a page holds', (rows) => rows.slice(70)],
    ['all but some of the first page were closed', (rows) => rows.slice(0, 20)],
    ['one was opened and one closed', (rows) => [pull(1001), ...rows.slice(1)]],
  ])('keeps the pages without a gap and without a row twice where %s', async (_name, change) => {
    const t = await list(3);
    t.hub.rows = change(t.hub.rows);
    t.frame();
    await t.pass(2 * ANSWER_MS); // the reads at once, and at most one of what is missing
    expect(t.shown()).toEqual(t.hub.rows.slice(0, 150));
  });
});
