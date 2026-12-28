// Answers that arrive late (ADR-1049 section 9; CONTRIBUTING.md "The frontend shows what the database holds"): an
// answer for a page that was left, for a list whose filters changed or for a milestone that is no longer the one of the
// address is never shown; the page shows what it reads for its current address only.
import { act, cleanup, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { listAnswer, M1, M2, milestoneRow, showAnswer } from '../core/milestones/fixtures';
import { listPath, milestoneWorld, onePath, open } from './milestones-kit';
import { readOn } from './reach';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

const EMPTY = { items: [], counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 }, next_cursor: null };

describe('late answers', () => {
  it('drops the answer of a page that was left', async () => {
    const t = await milestoneWorld();
    const late = deferred<unknown>();
    t.client.on(`GET ${listPath(t)}`, () => late.promise);
    open(t, `/o/${t.org}/milestones`);
    await waitFor(() => expect(t.client.calls.some((call) => call.target.startsWith(listPath(t)))).toBe(true));
    cleanup();
    await act(async () => late.resolve(EMPTY));
    expect(screen.queryByTestId('milestones.empty')).toBeNull();
  });

  it('drops the answers of a full list whose filters changed meanwhile', async () => {
    const t = await milestoneWorld();
    const first = deferred<unknown>();
    const page = await listAnswer(t, [milestoneRow(t)], { next_cursor: 'c1' });
    const more = deferred<unknown>();
    let calls = 0;
    t.client.on(`GET ${listPath(t)}`, (_body, target) => {
      calls += 1;
      if (calls === 1) return first.promise;
      if (target.includes('cursor=')) return more.promise;
      return page;
    });
    const { router } = open(t, `/o/${t.org}/milestones/all`);
    await waitFor(() => expect(calls).toBe(1));
    // the filter changes while the first page is read: its answer is not this list's
    act(() => void router.navigate(`/o/${t.org}/milestones/all?state=ended`));
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(1));
    await act(async () => first.resolve(EMPTY));
    expect(screen.getAllByTestId('milestones.row')).toHaveLength(1);
    // the filter changes while a further page is read: that page is not added
    readOn('milestones.all.rows');
    act(() => void router.navigate(`/o/${t.org}/milestones/all`));
    // the open list is read and shown before the late page arrives
    await waitFor(() => expect(calls).toBe(4));
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(1));
    await act(async () => {
      more.resolve({ ...EMPTY, items: [milestoneRow(t, { id: M2 })] });
      await new Promise((done) => setTimeout(done, 50));
    });
    expect(screen.getAllByTestId('milestones.row').map((row) => row.dataset.milestone)).toEqual([M1]);
  });

  it('reads every row the full list holds again after a reconnect, and drops a page asked for before that', async () => {
    const t = await milestoneWorld();
    const late = deferred<unknown>();
    const shown = () => screen.getAllByTestId('milestones.row').map((row) => row.dataset.milestone);
    const reconnect = () =>
      act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    const first = await listAnswer(t, [milestoneRow(t)], { next_cursor: 'c1' });
    const second = await listAnswer(t, [milestoneRow(t, { id: M2 })], { next_cursor: 'c2' });
    const asked: string[] = [];
    let short = false;
    t.client.on(`GET ${listPath(t)}`, (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor') ?? 'first';
      asked.push(cursor);
      if (cursor === 'c2') return late.promise;
      if (cursor === 'c1') return second;
      return short ? { ...first, next_cursor: null } : first;
    });
    open(t, `/o/${t.org}/milestones/all`);
    await waitFor(() => expect(shown()).toEqual([M1]));
    readOn('milestones.all.rows');
    await waitFor(() => expect(shown()).toEqual([M1, M2]));
    // both pages again, not the first one alone
    reconnect();
    await waitFor(() => expect(asked).toEqual(['first', 'c1', 'first', 'c1']));
    await act(async () => {
      await new Promise((done) => setTimeout(done, 50));
    });
    expect(shown()).toEqual([M1, M2]);
    // the page behind the old list arrives after the list was read again and ended earlier
    readOn('milestones.all.rows');
    await waitFor(() => expect(asked.at(-1)).toBe('c2'));
    short = true;
    reconnect();
    await waitFor(() => expect(shown()).toEqual([M1]));
    await act(async () => {
      late.resolve(second);
      await new Promise((done) => setTimeout(done, 50));
    });
    expect(shown()).toEqual([M1]);
  });

  it('shows a milestone of a new address only once its own answer is there', async () => {
    const t = await milestoneWorld();
    const answer = await showAnswer(t);
    const other = deferred<unknown>();
    t.client.on(`GET ${onePath(t, M1)}`, () => answer);
    t.client.on(`GET ${onePath(t, M2)}`, () => other.promise);
    const { router } = open(t, `/o/${t.org}/milestones/${M1}`);
    expect(await screen.findByTestId('milestone.summary')).toBeInTheDocument();
    act(() => void router.navigate(`/o/${t.org}/milestones/${M2}`));
    expect(await screen.findByTestId('milestone.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('milestone.summary')).toBeNull();
    await act(async () => other.resolve({ ...answer, milestone: { ...answer.milestone, id: M2 }, profiles: {} }));
    expect(await screen.findByTestId('milestone.summary')).toBeInTheDocument();
  });

  it('lists every milestone before the person and the log are known, without the workgroup choices', async () => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => EMPTY);
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    open(t, `/o/${t.org}/milestones/all`);
    expect(await screen.findByTestId('milestones.all.empty')).toBeInTheDocument();
    const wg = screen.getAllByTestId('calm.filter.select').find((select) => select.dataset.key === 'wg')!;
    expect([...(wg as HTMLSelectElement).options].map((option) => option.value)).toEqual(['']);
  });
});
