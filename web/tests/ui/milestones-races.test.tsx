// Answers that arrive late (ADR-1049 section 9; CONTRIBUTING.md "The frontend shows what the database holds"): an
// answer for a page that was left, for a list whose filters changed or for a milestone that is no longer the one of the
// address is never shown; the page shows what it reads for its current address only.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { listAnswer, M1, M2, milestoneRow, showAnswer } from '../core/milestones/fixtures';
import { listPath, milestoneWorld, onePath, open } from './milestones-kit';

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
    fireEvent.click(screen.getByTestId('milestones.all.rows.load-more'));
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
