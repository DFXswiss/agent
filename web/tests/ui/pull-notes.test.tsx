// The notes of tasks about a pull request on its page in jsdom (ADR-2925, `ui/records/PullNotes.tsx`,
// `core/records/notes.ts`, `core/records/sealed.ts` `readNoteTexts`) against a scripted hub: the clear facts from the
// Agent API, the texts from the authors' events, the newest five and a link to the list page of all, a note without a
// readable text, no card without a note, a failed read, and a newer note offered without moving the page; and the list
// page of every note (`ui/records/PullNotesAll.tsx`).
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import type { PullRef } from '../../src/core/pulls/address';
import { deepLinkPath, type DeepLinkFound, type DeepLinkHit } from '../../src/core/pulls/deeplink';
import { pullPath } from '../../src/core/records/api';
import type { NoteClass, PullNote } from '../../src/core/records/model';
import { readNotes } from '../../src/core/records/notes';
import { OPERATION_PARAMS, PULL_NOTE, readNoteTexts } from '../../src/core/records/sealed';
import { putTasks } from '../../src/core/store/slices/tasks';
import { LEAD } from '../../src/ui/records/NoteFacts';
import { NOTES_FRESH_MS, PullNotes } from '../../src/ui/records/PullNotes';
import { NOTES_PAGE, PullNotesAllScreen } from '../../src/ui/records/PullNotesAll';
import { AT, eventsRoute, HEAD, NO_EVENTS, NUMBER, putVerified, REPO, SESSION, TASK } from '../core/records/fixtures';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { held } from './task-page/kit';

const PULL: PullRef = { repo: REPO, number: NUMBER };
const PAGE = deepLinkPath(PULL);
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
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('the card', () => {
  it('shows class, head, task and text of each note', async () => {
    const t = await taskWorld();
    const classes: NoteClass[] = ['merge_blocker', 'task_todo', 'hint', 'measurement'];
    t.client.on(ROUTE(t), () => ({
      notes: classes.map((cls, n) => note(t, 9 - n, { class: cls })),
      next: null,
      total: 0,
    }));
    classes.forEach((_cls, n) => putText(t, 9 - n, `Finding ${n}`));
    show(t);
    expect(await screen.findByText('Finding 0')).toBeVisible();
    expect(shown()).toEqual([id(9), id(8), id(7), id(6)]);
    const first = within(screen.getAllByTestId('notes.note')[0]!);
    expect(first.getByTestId('notes.class')).toHaveTextContent('Merge blocker');
    expect(first.getByTestId('notes.head')).toHaveTextContent(HEAD.slice(0, 12));
    expect(first.getByTestId('notes.task')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(first.queryByTestId('notes.whole')).toBeNull();
    expect(screen.queryByTestId('notes.show-all')).toBeNull();
  });

  it('folds a long text behind its beginning', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE(t), () => ({ notes: [note(t, 2), note(t, 1)], next: null, total: 0 }));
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
    t.client.on(ROUTE(t), () => ({ notes: [note(t, 2, { wg_id: foreign }), note(t, 1)], next: null, total: 0 }));
    putText(t, 1, 'Another operation', {}, 'github.comment');
    show(t);
    await waitFor(() => expect(screen.getAllByTestId('notes.sealed')).toHaveLength(2));
    expect(document.body.textContent).not.toContain('Another operation');
  });

  it('reads and shows five and leads to all of them', async () => {
    const t = await taskWorld();
    const newest = Array.from({ length: 5 }, (_, n) => note(t, 40 - n));
    let total: number | null = 1234;
    t.client.on(ROUTE(t), () => ({ notes: newest, next: newest[4]!.id, total }));
    show(t);
    expect(await screen.findAllByTestId('notes.note')).toHaveLength(5);
    expect(t.client.of(ROUTE(t))[0]!.target).toMatch(/\?limit=5$/);
    const link = screen.getByTestId('notes.show-all');
    expect(link).toHaveAttribute('href', `${PAGE}/notes/${t.org}`);
    expect(link).toHaveTextContent('Show all 1,234 notes');
    cleanup();
    total = null; // more than the hub counts
    show(t);
    expect(await screen.findByTestId('notes.show-all')).toHaveTextContent(/^Show all, more than 1,000 notes$/);
  });

  it('is absent without a note and for a pull request the hub does not keep', async () => {
    const t = await taskWorld();
    let empty = true;
    t.client.on(ROUTE(t), () => {
      if (empty) return { notes: [], next: null, total: 0 };
      throw new HubError('not_found', 404);
    });
    show(t);
    await waitFor(() => expect(t.client.of(ROUTE(t))).toHaveLength(1));
    expect(screen.queryByTestId('notes.section')).toBeNull();
    empty = false;
    await expect(readNotes(t, t.org, PULL, 10)).rejects.toMatchObject({ code: 'not_found' });
    expect(screen.queryByTestId('notes.section')).toBeNull();
  });

  it('says that the read failed and reads again', async () => {
    const t = await taskWorld();
    let broken = true;
    t.client.on(ROUTE(t), () => {
      if (broken) throw new HubError('unavailable', 503);
      return { notes: [note(t, 1)], next: null, total: 0 };
    });
    show(t);
    expect(await screen.findByTestId('notes.failed')).toBeVisible();
    broken = false;
    fireEvent.click(screen.getByTestId('notes.retry'));
    expect(await screen.findByTestId('notes.note')).toBeVisible();
    expect(screen.queryByTestId('notes.failed')).toBeNull();
  });

  it('takes the message of a failed read away once a later look succeeds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let broken = true;
    t.client.on(ROUTE(t), () => {
      if (broken) throw new HubError('unavailable', 503);
      return { notes: [note(t, 1)], next: null, total: 1 };
    });
    show(t);
    expect(await screen.findByTestId('notes.failed')).toBeVisible();
    broken = false;
    await act(() => vi.advanceTimersByTimeAsync(NOTES_FRESH_MS));
    expect(await screen.findByTestId('notes.note')).toBeVisible();
    expect(screen.queryByTestId('notes.failed')).toBeNull();
  });

  it('shows the notes of a pull request without a task, and no failed read of such an organization', async () => {
    const t = await taskWorld();
    const none = { hits: [], tasks: [] } as unknown as DeepLinkFound;
    const card = () => mount(t, [{ path: '/', element: <PullNotes pull={PULL} found={none} /> }], '/');
    const own = { org_id: t.org, role: 'member', private: false, default_wg: t.wg };
    t.store.update('me', (me) => ({ ...me, profile: { orgs: [own] } }));
    for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
    t.client.on(ROUTE(t), () => {
      throw new HubError('unavailable', 503);
    });
    card();
    await waitFor(() => expect(t.client.of(ROUTE(t))).toHaveLength(1));
    expect(screen.queryByTestId('notes.section')).toBeNull();
    cleanup();
    t.client.on(ROUTE(t), () => ({ notes: [note(t, 1)], next: null, total: 1 }));
    card();
    expect(await screen.findByTestId('notes.note')).toBeVisible();
  });

  it('names the task of a note by the number the browser knows', async () => {
    const t = await taskWorld();
    putTasks(t.store, [taskRow(t, { task_id: TASK, number: 17 }) as never]);
    t.client.on(ROUTE(t), () => ({ notes: [note(t, 2), note(t, 1, { task_id: id(77) })], next: null, total: 2 }));
    show(t);
    await screen.findAllByTestId('notes.note');
    expect(screen.getAllByTestId('notes.task').map((link) => link.textContent)).toEqual(['Task #17', 'Open the task']);
  });

  it('names the organization of each card while several hold notes', async () => {
    const t = await taskWorld();
    const other = '0190f000-0000-7000-8000-0000000000f2';
    putVerified(t, 'org.profile', {}, { name: 'Example Labs' }, t.org);
    for (const scope of [t.org, t.wg, other]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
    t.client.on(ROUTE(t), () => ({ notes: [note(t, 1)], next: null, total: 1 }));
    t.client.on(`GET ${pullPath(other, PULL)}/notes`, () => ({ notes: [note(t, 2)], next: null, total: 1 }));
    const hits = [t.org, other].map((org) => ({ org, link: { taskId: TASK, wg: t.wg }, writer: true }));
    const found = { hits, tasks: [] } as unknown as DeepLinkFound;
    mount(t, [{ path: '/', element: <PullNotes pull={PULL} found={found} /> }], '/');
    await waitFor(() => expect(shown()).toEqual([id(1), id(2)]));
    expect(screen.getAllByTestId('notes.org').map((name) => name.textContent)).toEqual([
      'Example Labs',
      'Unnamed organization',
    ]);
  });

  it('shows no answer for the pull request the page has left, neither of the first read nor of a look', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    const NEXT: PullRef = { repo: REPO, number: NUMBER + 1 };
    const LAST: PullRef = { repo: REPO, number: NUMBER + 2 };
    const answers = [held<unknown>(), held<unknown>()];
    let reads = 0;
    t.client.on(ROUTE(t), () => answers[0]!.promise);
    t.client.on(`GET ${pullPath(t.org, NEXT)}/notes`, () => {
      reads += 1;
      return reads === 1 ? { notes: [note(t, 5)], next: null, total: 1 } : answers[1]!.promise;
    });
    t.client.on(`GET ${pullPath(t.org, LAST)}/notes`, () => ({ notes: [note(t, 7)], next: null, total: 1 }));
    for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
    const hit = { org: t.org, link: { taskId: TASK, wg: t.wg }, writer: true };
    const found = { hits: [hit], tasks: [] } as unknown as DeepLinkFound;
    function Page() {
      const [pull, setPull] = useState(PULL);
      return (
        <>
          <button type="button" onClick={() => setPull(pull === PULL ? NEXT : LAST)}>
            Next
          </button>
          <PullNotes pull={pull} found={found} />
        </>
      );
    }
    mount(t, [{ path: '/', element: <Page /> }], '/');
    const next = screen.getByRole('button', { name: 'Next' });
    fireEvent.click(next);
    await waitFor(() => expect(shown()).toEqual([id(5)]));
    await act(async () => answers[0]!.resolve({ notes: [note(t, 1)], next: null, total: 1 }));
    expect(shown()).toEqual([id(5)]);
    await act(() => vi.advanceTimersByTimeAsync(NOTES_FRESH_MS));
    expect(reads).toBe(2);
    fireEvent.click(next);
    await waitFor(() => expect(shown()).toEqual([id(7)]));
    await act(async () => answers[1]!.resolve({ notes: [note(t, 6)], next: null, total: 1 }));
    expect(shown()).toEqual([id(7)]);
    expect(screen.queryByTestId('notes.fresh')).toBeNull();
  });

  it('keeps the page while a look fails or finds the same notes, and looks not at all while it is hidden', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    // the document's own value, shadowed for this test and given back by removing the shadow
    let visibility: DocumentVisibilityState = 'visible';
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
    try {
      const t = await taskWorld();
      let broken = false;
      t.client.on(ROUTE(t), () => {
        if (broken) throw new HubError('unavailable', 503);
        return { notes: [note(t, 1)], next: null, total: 1 };
      });
      show(t);
      await screen.findByTestId('notes.note');
      const look = async (reads: number) => {
        await act(() => vi.advanceTimersByTimeAsync(NOTES_FRESH_MS));
        expect(t.client.of(ROUTE(t))).toHaveLength(reads);
        expect(shown()).toEqual([id(1)]);
        expect(screen.queryByTestId('notes.fresh')).toBeNull();
        expect(screen.queryByTestId('notes.failed')).toBeNull();
      };
      await look(2);
      broken = true;
      await look(3);
      visibility = 'hidden';
      await look(3);
      visibility = 'visible';
      await look(4);
    } finally {
      delete (document as { visibilityState?: DocumentVisibilityState }).visibilityState;
    }
  });

  it('offers a newer note without moving the page', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let notes = [note(t, 1)];
    t.client.on(ROUTE(t), () => ({ notes, next: null, total: notes.length }));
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
    t.client.on(ROUTE(t), () => ({ notes, next: null, total: notes.length }));
    show(t);
    await waitFor(() => expect(t.client.of(ROUTE(t))).toHaveLength(1));
    // a look that finds none changes nothing
    await act(() => vi.advanceTimersByTimeAsync(NOTES_FRESH_MS));
    expect(t.client.of(ROUTE(t))).toHaveLength(2);
    expect(screen.queryByTestId('notes.section')).toBeNull();
    notes = [note(t, 1)];
    await act(() => vi.advanceTimersByTimeAsync(NOTES_FRESH_MS));
    expect(await screen.findByTestId('notes.note')).toBeVisible();
  });
});

describe('the list page', () => {
  const open = (t: TaskWorld, path: string) => {
    for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
    return mount(
      t,
      [
        { path: '/github/:owner/:repo/pull/:number/notes/:org', element: <PullNotesAllScreen /> },
        { path: '/github/:owner/:repo/pull/:number', element: <p data-testid="pull-page">pull</p> },
      ],
      path,
    );
  };

  /** The reader reaches the end of the rows, here with the Tab key (jsdom has no `IntersectionObserver`). */
  const reachEnd = () => act(() => screen.getByTestId('notes.all.rows.older').focus());

  it('lists every note a page at a time, by class, text and order', async () => {
    const t = await taskWorld();
    const newest = Array.from({ length: NOTES_PAGE }, (_, n) => note(t, 40 - n));
    t.client.on(ROUTE(t), (_body, target) =>
      target.includes('before=')
        ? { notes: [note(t, 1, { class: 'merge_blocker' })], next: null, total: 21 }
        : { notes: newest, next: newest.at(-1)!.id, total: 21 },
    );
    putText(t, 1, 'The oldest finding');
    const { router } = open(t, `${PAGE}/notes/${t.org}`);
    await waitFor(() => expect(shown()).toHaveLength(NOTES_PAGE));
    expect(screen.getByTestId('notes.all.title')).toHaveTextContent(`#${NUMBER}`);
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
    expect(screen.queryByTestId('notes.all.read')).toBeNull();
    reachEnd();
    await waitFor(() => expect(shown()).toHaveLength(NOTES_PAGE + 1));
    expect(t.client.of(ROUTE(t)).map((call) => call.target.split('?')[1])).toEqual([
      `limit=${NOTES_PAGE}`,
      `limit=${NOTES_PAGE}&before=${newest.at(-1)!.id}`,
    ]);
    expect(await screen.findByText('The oldest finding')).toBeVisible();
    fireEvent.change(screen.getByTestId('notes.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(shown()[0]).toBe(id(1)));
    await act(() => router.navigate(`${PAGE}/notes/${t.org}?class=merge_blocker`));
    await waitFor(() => expect(shown()).toEqual([id(1)]));
    await act(() => router.navigate(`${PAGE}/notes/${t.org}#q=oldest%20finding`));
    await waitFor(() => expect(shown()).toEqual([id(1)]));
    fireEvent.click(screen.getByTestId('notes.all.back'));
    expect(await screen.findByTestId('pull-page')).toBeVisible();
  });

  it('says that there is no note', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE(t), () => ({ notes: [], next: null, total: 0 }));
    open(t, `${PAGE}/notes/${t.org}`);
    await waitFor(() => expect(screen.getByTestId('notes.all.empty')).toHaveAttribute('data-status', 'ready'));
  });

  /** Four notes, one a page. */
  const single = (t: TaskWorld) =>
    t.client.on(ROUTE(t), (_body, target) => {
      const at = Number(/before=.*?0*(\d+)$/.exec(target)?.[1] ?? 5) - 1;
      return {
        notes: [note(t, at, { class: at === 3 ? 'measurement' : 'hint' })],
        next: at > 1 ? id(at) : null,
        total: 4,
      };
    });

  it('reads every page by itself for the oldest first', async () => {
    const t = await taskWorld();
    single(t);
    open(t, `${PAGE}/notes/${t.org}?sort=oldest`);
    await waitFor(() => expect(shown()).toEqual([id(1), id(2), id(3), id(4)]));
    expect(t.client.of(ROUTE(t))).toHaveLength(4);
    expect(screen.queryByTestId('notes.all.read')).toBeNull();
  });

  it('reads a page once when the reader is at the end of the list as well', async () => {
    // an end in view from the start: the list asks for the page that the order asks for
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(private readonly report: (entries: { isIntersecting: boolean }[]) => void) {}
        observe() {
          this.report([{ isIntersecting: true }]);
        }
        disconnect() {}
      },
    );
    const t = await taskWorld();
    single(t);
    open(t, `${PAGE}/notes/${t.org}?sort=oldest`);
    await waitFor(() => expect(shown()).toEqual([id(1), id(2), id(3), id(4)]));
    const targets = t.client.of(ROUTE(t)).map((call) => call.target);
    expect(targets).toHaveLength(4);
    expect(new Set(targets).size).toBe(4);
  });

  it('asks for each text once while further pages arrive', async () => {
    const t = await taskWorld();
    single(t);
    open(t, `${PAGE}/notes/${t.org}?sort=oldest`);
    let answer = (_events: typeof NO_EVENTS) => {};
    const slow = new Promise<typeof NO_EVENTS>((resolve) => (answer = resolve));
    t.client.on(eventsRoute(t.wg), () => slow);
    await waitFor(() => expect(shown()).toHaveLength(4));
    const asked = () =>
      t.client.of(eventsRoute(t.wg)).flatMap((call) => new URLSearchParams(call.target.split('?')[1]).getAll('ref'));
    await waitFor(() => expect(asked().sort()).toEqual([id(1), id(2), id(3), id(4)]));
    expect(screen.getAllByTestId('notes.loading')).toHaveLength(4);
    await act(async () => answer(NO_EVENTS));
    await waitFor(() => expect(screen.getAllByTestId('notes.sealed')).toHaveLength(4));
    expect(asked()).toHaveLength(4);
  });

  it('goes on below a filter without a match and says how many notes are read', async () => {
    const t = await taskWorld();
    // two matches on the second page: the focus goes on to the first one, and only at the last one it asks for more
    t.client.on(ROUTE(t), (_body, target) =>
      target.includes('before=')
        ? { notes: [3, 2].map((n) => note(t, n, { class: 'measurement' })), next: id(2), total: 4 }
        : { notes: [note(t, 4, { class: 'hint' })], next: id(4), total: 4 },
    );
    open(t, `${PAGE}/notes/${t.org}?class=measurement`);
    expect(await screen.findByTestId('notes.all.read')).toHaveTextContent(/^Notes read so far: 1$/);
    expect(screen.queryAllByTestId('notes.note')).toHaveLength(0);
    reachEnd();
    await waitFor(() => expect(shown()).toEqual([id(3), id(2)]));
    expect(screen.getByTestId('notes.all.read')).toHaveAttribute('data-count', '3');
  });

  it('keeps the notes read so far when a further page fails, and reads it again', async () => {
    const t = await taskWorld();
    let broken = true;
    t.client.on(ROUTE(t), (_body, target) => {
      if (!target.includes('before=')) return { notes: [note(t, 2)], next: id(2), total: 2 };
      if (broken) throw new HubError('unavailable', 503);
      return { notes: [note(t, 1)], next: null, total: 2 };
    });
    open(t, `${PAGE}/notes/${t.org}`);
    await screen.findByTestId('notes.note');
    reachEnd();
    expect(await screen.findByTestId('notes.all.rows.retry')).toBeVisible();
    expect(shown()).toEqual([id(2)]);
    broken = false;
    fireEvent.click(screen.getByTestId('notes.all.rows.retry'));
    await waitFor(() => expect(shown()).toEqual([id(2), id(1)]));
    expect(screen.queryByTestId('notes.all.rows.retry')).toBeNull();
  });

  it('says that the notes could not be read, and reads them again', async () => {
    const t = await taskWorld();
    let broken = true;
    t.client.on(ROUTE(t), () => {
      if (broken) throw new HubError('unavailable', 503);
      return { notes: [note(t, 1)], next: null, total: 1 };
    });
    open(t, `${PAGE}/notes/${t.org}`);
    expect(await screen.findByTestId('notes.all.failed')).toBeVisible();
    broken = false;
    fireEvent.click(screen.getByTestId('notes.all.retry'));
    await waitFor(() => expect(shown()).toEqual([id(1)]));
  });

  it('says that a malformed address is none and reads nothing', async () => {
    const t = await taskWorld();
    for (const path of [`${PAGE}/notes/not-an-organization`, `/github/${REPO}/pull/0/notes/${t.org}`]) {
      open(t, path);
      expect(await screen.findByTestId('notes.all.invalid')).toBeVisible();
      cleanup();
    }
    expect(t.client.calls.filter((call) => call.target.includes('/notes'))).toEqual([]);
  });
});

describe('the answers and the texts', () => {
  it('refuses an answer out of contract', async () => {
    const t = await taskWorld();
    for (const answer of [
      null,
      { notes: [] },
      { notes: [note(t, 1, { class: 'defect' as NoteClass })], next: null, total: 0 },
      { notes: Array.from({ length: 11 }, (_, n) => note(t, n + 1)), next: null, total: 0 },
      { notes: [], next: 'x', total: 0 },
      { notes: [], next: null },
      { notes: [], next: null, total: -1 },
    ]) {
      t.client.on(ROUTE(t), () => answer);
      await expect(readNotes(t, t.org, PULL, 10)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('takes a text only from the note of that ID, task and repository', async () => {
    const t = await taskWorld();
    for (const scope of [t.org, t.wg]) t.client.on(eventsRoute(scope), () => NO_EVENTS);
    putText(t, 1, 'Right');
    putText(t, 2, 'Another repository', { repo: 'example-org/other' });
    putText(t, 3, 'Another task');
    // an event the reader could not verify gives no text
    const entry = putText(t, 5, 'Not verified');
    putEvents(t.store, t.wg, [{ ...entry, status: 'unverifiable' }]);
    const rows = [note(t, 5), note(t, 1), note(t, 2), note(t, 3, { task_id: id(77) }), note(t, 4)];
    const found = await readNoteTexts(t.context, t.org, REPO, rows);
    expect([...found]).toEqual([[id(1), 'Right']]);
  });
});
