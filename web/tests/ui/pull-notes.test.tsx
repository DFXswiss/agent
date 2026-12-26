// The notes of tasks about a pull request on its page in jsdom (ADR-2925, `ui/records/PullNotes.tsx`,
// `core/records/notes.ts`, `core/records/sealed.ts` `readNoteTexts`) against a scripted hub: the clear facts from the
// Agent API, the texts from the authors' events, the newest ten first and older ones on request, a note without a
// readable text, no card without a note, a failed read, and a newer note offered without moving the page.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import type { PullRef } from '../../src/core/pulls/address';
import type { DeepLinkFound, DeepLinkHit } from '../../src/core/pulls/deeplink';
import { pullPath } from '../../src/core/records/api';
import type { NoteClass, PullNote } from '../../src/core/records/model';
import { readNotes } from '../../src/core/records/notes';
import { OPERATION_PARAMS, PULL_NOTE, readNoteTexts } from '../../src/core/records/sealed';
import { LEAD, NOTES_FRESH_MS, PullNotes } from '../../src/ui/records/PullNotes';
import { AT, eventsRoute, HEAD, NO_EVENTS, NUMBER, putVerified, REPO, SESSION, TASK } from '../core/records/fixtures';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const PULL: PullRef = { repo: REPO, number: NUMBER };
const id = (n: number): string => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;
const ROUTE = (t: TaskWorld) => `GET ${pullPath(t.org, PULL)}/notes`;

const note = (t: TaskWorld, n: number, extra: Partial<PullNote> = {}): PullNote => ({
  id: id(n),
  wg_id: t.wg,
  class: 'hint',
  head_sha: HEAD,
  session_id: SESSION,
  task_id: TASK,
  at: AT,
  ...extra,
});

/** The sealed parameters of the `pull.note` that wrote note `n`, as the event reader holds them. */
const putText = (t: TaskWorld, n: number, text: string, params: Record<string, unknown> = {}, type = PULL_NOTE) =>
  putVerified(
    t,
    OPERATION_PARAMS,
    { ref: id(n), session: SESSION, task: TASK },
    { operation_id: id(n), type, params: { repo: REPO, number: NUMBER, class: 'hint', text, ...params } },
  );

function show(t: TaskWorld) {
  for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
  const hit = { org: t.org, link: { taskId: TASK, wg: t.wg }, writer: true } as unknown as DeepLinkHit;
  const found = { hits: [hit], tasks: [] } as unknown as DeepLinkFound;
  mount(t, [{ path: '/', element: <PullNotes pull={PULL} found={found} /> }], '/');
}

const shown = () => screen.getAllByTestId('notes.note').map((item) => item.getAttribute('data-note'));

afterEach(() => {
  vi.useRealTimers();
});

describe('the card', () => {
  it('shows class, head, task and text of each note', async () => {
    const t = await taskWorld();
    const classes: NoteClass[] = ['merge_blocker', 'task_todo', 'hint', 'measurement'];
    t.client.on(ROUTE(t), () => ({ notes: classes.map((cls, n) => note(t, 9 - n, { class: cls })), next: null }));
    classes.forEach((_cls, n) => putText(t, 9 - n, `Finding ${n}`));
    show(t);
    expect(await screen.findByText('Finding 0')).toBeVisible();
    expect(shown()).toEqual([id(9), id(8), id(7), id(6)]);
    const first = within(screen.getAllByTestId('notes.note')[0]!);
    expect(first.getByTestId('notes.class')).toHaveTextContent('Merge blocker');
    expect(first.getByTestId('notes.head')).toHaveTextContent(HEAD.slice(0, 12));
    expect(first.getByTestId('notes.task')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(first.queryByTestId('notes.whole')).toBeNull();
    expect(screen.queryByTestId('notes.more')).toBeNull();
  });

  it('folds a long text behind its beginning', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE(t), () => ({ notes: [note(t, 2), note(t, 1)], next: null }));
    putText(t, 2, `Short line\nand the evidence`);
    putText(t, 1, 'x'.repeat(LEAD + 1));
    show(t);
    expect(await screen.findByText('Short line')).toBeVisible();
    const [lines, long] = screen.getAllByTestId('notes.note');
    fireEvent.click(within(lines!).getByTestId('notes.whole.toggle'));
    expect(within(lines!).getByTestId('notes.whole.text').textContent).toBe('Short line\nand the evidence');
    expect(within(long!).getByTestId('notes.text')).toHaveTextContent(`${'x'.repeat(LEAD)} …`);
  });

  it('says that a text cannot be opened here', async () => {
    const t = await taskWorld();
    const foreign = '0190f000-0000-7000-8000-0000000000f1';
    t.client.on(ROUTE(t), () => ({ notes: [note(t, 2, { wg_id: foreign }), note(t, 1)], next: null }));
    putText(t, 1, 'Another operation', {}, 'github.comment');
    show(t);
    await waitFor(() => expect(screen.getAllByTestId('notes.sealed')).toHaveLength(2));
    expect(document.body.textContent).not.toContain('Another operation');
  });

  it('shows ten and more of them on request, up to the oldest', async () => {
    const t = await taskWorld();
    const newest = Array.from({ length: 12 }, (_, n) => note(t, 40 - n));
    t.client.on(ROUTE(t), (_body, target) =>
      target.includes('before=') ? { notes: [note(t, 1)], next: null } : { notes: newest, next: newest[11]!.id },
    );
    show(t);
    expect(await screen.findAllByTestId('notes.note')).toHaveLength(10);
    fireEvent.click(screen.getByTestId('notes.more'));
    await waitFor(() => expect(shown()).toHaveLength(13));
    expect(shown()[12]).toBe(id(1));
    expect(t.client.of(ROUTE(t)).at(-1)!.target).toContain(`before=${newest[11]!.id}`);
    expect(screen.queryByTestId('notes.more')).toBeNull();
  });

  it('is absent without a note and for a pull request the hub does not keep', async () => {
    const t = await taskWorld();
    let empty = true;
    t.client.on(ROUTE(t), () => {
      if (empty) return { notes: [], next: null };
      throw new HubError('not_found', 404);
    });
    show(t);
    await waitFor(() => expect(t.client.of(ROUTE(t))).toHaveLength(1));
    expect(screen.queryByTestId('notes.section')).toBeNull();
    empty = false;
    await expect(readNotes(t, t.org, PULL, null)).rejects.toMatchObject({ code: 'not_found' });
    expect(screen.queryByTestId('notes.section')).toBeNull();
  });

  it('says that the read failed and reads again', async () => {
    const t = await taskWorld();
    let broken = true;
    t.client.on(ROUTE(t), () => {
      if (broken) throw new HubError('unavailable', 503);
      return { notes: [note(t, 1)], next: null };
    });
    show(t);
    expect(await screen.findByTestId('notes.failed')).toBeVisible();
    broken = false;
    fireEvent.click(screen.getByTestId('notes.retry'));
    expect(await screen.findByTestId('notes.note')).toBeVisible();
    expect(screen.queryByTestId('notes.failed')).toBeNull();
  });

  it('offers a newer note without moving the page', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let notes = [note(t, 1)];
    t.client.on(ROUTE(t), () => ({ notes, next: null }));
    show(t);
    await screen.findByTestId('notes.note');
    notes = [note(t, 2), note(t, 1)];
    await act(() => vi.advanceTimersByTimeAsync(NOTES_FRESH_MS));
    expect(await screen.findByTestId('notes.fresh')).toBeVisible();
    expect(shown()).toEqual([id(1)]);
    fireEvent.click(screen.getByTestId('notes.fresh.show'));
    expect(shown()).toEqual([id(2), id(1)]);
    expect(screen.queryByTestId('notes.fresh')).toBeNull();
  });

  it('shows a first note by itself', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let notes: PullNote[] = [];
    t.client.on(ROUTE(t), () => ({ notes, next: null }));
    show(t);
    await waitFor(() => expect(t.client.of(ROUTE(t))).toHaveLength(1));
    notes = [note(t, 1)];
    await act(() => vi.advanceTimersByTimeAsync(NOTES_FRESH_MS));
    expect(await screen.findByTestId('notes.note')).toBeVisible();
  });
});

describe('the answers and the texts', () => {
  it('refuses an answer out of contract', async () => {
    const t = await taskWorld();
    for (const answer of [
      null,
      { notes: [] },
      { notes: [note(t, 1, { class: 'defect' as NoteClass })], next: null },
      { notes: Array.from({ length: 51 }, (_, n) => note(t, n + 1)), next: null },
      { notes: [], next: 'x' },
    ]) {
      t.client.on(ROUTE(t), () => answer);
      await expect(readNotes(t, t.org, PULL, null)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('takes a text only from the note of that ID, task and repository', async () => {
    const t = await taskWorld();
    for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
    putText(t, 1, 'Right');
    putText(t, 2, 'Another repository', { repo: 'example-org/other' });
    putText(t, 3, 'Another task');
    const rows = [note(t, 1), note(t, 2), note(t, 3, { task_id: id(77) }), note(t, 4)];
    const found = await readNoteTexts(t, t.org, REPO, rows);
    expect([...found]).toEqual([[id(1), 'Right']]);
  });
});
