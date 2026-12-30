// U-WEB-task-whiteboard-page (06-web.md section 6.1; calm pages C4): the page of a task's whiteboard - the search over
// text and author, which keeps an entry a person edits; "oldest first" only of the whole board, whose pages are read
// first; and the sentence of a search without a match.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { uuid7 } from '../../../src/core/encoding/ids';
import { putEvents } from '../../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { taskBoard } from '../../../src/core/whiteboards/location';
import { BoardScreen, BoardVersionsScreen } from '../../../src/ui/screens/task/BoardScreen';
import { taskRow } from '../../core/tasks/world';
import { boardEvent, boardWorld, entryId } from '../../core/whiteboards/world';
import { entry, meta, mountPath, TASK } from '../ticketing-kit';

const BOARDS = 'GET /v1/whiteboards';
const TEXTS = ['Alpha plan', 'Beta plan', 'Gamma notes'];

/** The board of the task with `texts`, the third one of another person; the hub has a second page behind `gate`. */
async function world(gate: Promise<void> | null = null, texts: readonly string[] = TEXTS) {
  const t = await boardWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  putEvents(t.store, t.org, [
    entry(t, t.org, 900, { kind: 'member.profile', ref: t.ada.id, author: t.ada.id }, { display_name: 'Ada Admin' }),
    entry(t, t.org, 901, { kind: 'member.profile', ref: t.bob.id, author: t.bob.id }, { display_name: 'Bob Builder' }),
  ]);
  t.client.on(BOARDS, async (_body, target) => {
    if (!target.includes('before=')) return { entries: [], next_before: gate === null ? null : 'c1', total: 3 };
    await gate;
    return { entries: [], next_before: null, total: 3 };
  });
  mountPath(t, '/o/:org/t/:task/whiteboard', <BoardScreen />, `/o/${t.org}/t/${TASK}/whiteboard`);
  await screen.findByTestId('whiteboard.empty');
  act(() =>
    putEvents(
      t.store,
      t.wg,
      texts.map((text, n) => {
        const author = n === 2 ? t.bob.id : t.ada.id;
        const at = { org: t.org, scope: 'wg', scope_id: t.wg, wg: t.wg, task: TASK };
        return entry(
          t,
          t.wg,
          20 + n,
          { ...at, kind: 'whiteboard.entry', ref: `ref-${n}`, author },
          { level: 'task', text },
        );
      }),
    ),
  );
  return t;
}

const shown = () => screen.queryAllByTestId('whiteboard.item').map((item) => item.dataset.entry);
const search = (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } });
/** Opens the editor of the note at `index` and types a draft that is not saved. */
function draft(index: number, value: string) {
  const note = within(screen.getAllByTestId('whiteboard.item')[index]!);
  fireEvent.click(note.getByTestId('whiteboard.note.more'));
  fireEvent.click(note.getByTestId('whiteboard.item.edit'));
  fireEvent.change(note.getByTestId('whiteboard.editor.text'), { target: { value } });
}
const drafted = (index: number) =>
  within(screen.getAllByTestId('whiteboard.item')[index]!).getByTestId('whiteboard.editor.text');

describe('the page of the whiteboard of a task', () => {
  it('searches text and author, and says when no entry matches', async () => {
    await world();
    expect(shown()).toEqual(['ref-2', 'ref-1', 'ref-0']);
    search('PLAN');
    await waitFor(() => expect(shown()).toEqual(['ref-1', 'ref-0']));
    // no number of the hits, to a screen reader neither (E-101)
    expect(screen.getAllByTestId('whiteboard.item')[0]!.closest('[aria-setsize]')).toHaveAttribute(
      'aria-setsize',
      '-1',
    );
    search('bob');
    await waitFor(() => expect(shown()).toEqual(['ref-2']));
    search('nowhere');
    expect(await screen.findByTestId('whiteboard.none')).toHaveTextContent('No entry matches this selection.');
    search('');
    await waitFor(() => expect(shown()).toHaveLength(3));
  });

  it('finds a deleted note and one that cannot be read by the sentence they show', async () => {
    const t = await world();
    const at = { org: t.org, scope: 'wg', scope_id: t.wg, wg: t.wg, task: TASK };
    const gone = { ...at, kind: 'whiteboard.delete', ref: 'ref-0', author: t.ada.id };
    const unread = { header: { ...at, kind: 'whiteboard.entry', ref: '' } };
    act(() =>
      putEvents(t.store, t.wg, [
        entry(t, t.wg, 30, gone, { base_event_id: uuid7() }),
        { ...entry(t, t.wg, 31, {}, null), event: unread, header: null, status: 'locked' },
      ]),
    );
    await waitFor(() => expect(shown()).toHaveLength(4));
    search('was deleted');
    await waitFor(() => expect(shown()).toEqual(['ref-0']));
    search('not readable');
    await waitFor(() => expect(shown()).toHaveLength(1));
    expect(screen.getByTestId('whiteboard.item')).toHaveAttribute('data-type', 'locked');
  });

  it('says of a search without a match that further entries are not read yet', async () => {
    await world(new Promise<void>(() => undefined));
    search('nowhere');
    expect(await screen.findByTestId('whiteboard.none')).toHaveTextContent(
      'No entry loaded so far matches this selection.',
    );
  });

  it('lists every version of an entry on the page behind it and leads back to the board', async () => {
    const t = await boardWorld();
    putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
    meta(t, 10, TASK, { title: 'Own task' });
    const board = taskBoard(t.org, t.wg, TASK);
    const [ref, another] = [await entryId('versions'), await entryId('another')];
    const first = await boardEvent(t, board, 'whiteboard.entry', ref, { level: 'task', text: 'Alpha plan' });
    const base = (first as { readonly header: { readonly id: string } }).header.id;
    const edit = await boardEvent(t, board, 'whiteboard.edit', ref, { text: 'Beta plan', base_event_id: base });
    // the browser holds another entry of the board, and nothing of this one before the hub answers
    const at = { org: t.org, scope: 'wg', scope_id: t.wg, wg: t.wg, task: TASK, ref: another, author: t.ada.id };
    const other = entry(t, t.wg, 22, { ...at, kind: 'whiteboard.entry' }, { level: 'task', text: 'Other' });
    putEvents(t.store, t.wg, [other]);
    const history = `GET /v1/whiteboards/${ref}/history`;
    const time = '2026-11-21T12:00:01.000Z';
    const stored = (seq: number, event: unknown) => ({ scope_seq: seq, received_at: time, event });
    // a page of the hub is newest first
    t.client.on(history, () => ({ events: [stored(21, edit), stored(20, first)], next_before: null, total: 2 }));
    const path = '/o/:org/t/:task/whiteboard/:entry/history';
    mountPath(t, path, <BoardVersionsScreen />, `/o/${t.org}/t/${TASK}/whiteboard/${ref}/history`);
    await waitFor(() => expect(screen.getAllByTestId('whiteboard.history.version')).toHaveLength(2));
    expect(screen.getByTestId('whiteboard.versions.back')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}?tab=whiteboard`,
    );
    expect(t.client.of(history)).toHaveLength(1);
    // the search looks through what the versions hold
    search('beta');
    await waitFor(() => expect(screen.getAllByTestId('whiteboard.history.version')).toHaveLength(1));
  });

  it('says one sentence of an empty board, also while a search is on', async () => {
    const t = await boardWorld();
    putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
    t.client.on(BOARDS, () => ({ entries: [], next_before: null, total: 0 }));
    mountPath(t, '/o/:org/t/:task/whiteboard', <BoardScreen />, `/o/${t.org}/t/${TASK}/whiteboard#q=plan`);
    expect(await screen.findByTestId('whiteboard.empty')).toHaveTextContent('No entries yet.');
    expect(screen.queryByTestId('whiteboard.none')).toBeNull();
  });

  it('keeps an entry that is being edited while the search is on', async () => {
    await world();
    draft(2, 'Alpha draft');
    search('gamma');
    await waitFor(() => expect(shown()).toEqual(['ref-2', 'ref-0']));
    expect(drafted(1)).toHaveValue('Alpha draft');
    fireEvent.click(screen.getByTestId('whiteboard.editor.cancel'));
    await waitFor(() => expect(shown()).toEqual(['ref-2']));
  });

  it('keeps an entry that is being edited where the window of the entries does not reach it', async () => {
    await world(null, [...TEXTS, ...Array.from({ length: 70 }, (_, n) => `Filler ${n}`)]);
    search('alpha');
    await waitFor(() => expect(shown()).toEqual(['ref-0']));
    draft(0, 'Alpha draft');
    // 71 entries stay, the edited one last of them, and the window holds at most the first 60
    search('filler');
    await waitFor(() => expect(shown()[0]).toBe('ref-72'));
    expect(shown().length).toBeLessThanOrEqual(61);
    expect(shown().at(-1)).toBe('ref-0');
    expect(drafted(shown().length - 1)).toHaveValue('Alpha draft');
  });

  it('stands oldest first only once the whole board is read, and keeps a draft meanwhile', async () => {
    let release = () => {};
    const t = await world(
      new Promise<void>((resolve) => {
        release = resolve;
      }),
    );
    expect(shown()).toEqual(['ref-2', 'ref-1', 'ref-0']);
    draft(2, 'Alpha draft');
    fireEvent.change(screen.getByTestId('task.whiteboard.page.sort'), { target: { value: 'oldest' } });
    expect(await screen.findByTestId('whiteboard.whole')).toHaveTextContent('Reading every entry …');
    expect(shown()).toEqual(['ref-2', 'ref-1', 'ref-0']);
    expect(drafted(2)).toHaveValue('Alpha draft');
    await waitFor(() => expect(t.client.of(BOARDS).at(-1)!.target).toContain('before=c1'));
    await act(async () => release());
    await waitFor(() => expect(shown()).toEqual(['ref-0', 'ref-1', 'ref-2']));
    expect(screen.queryByTestId('whiteboard.whole')).toBeNull();
    expect(drafted(0)).toHaveValue('Alpha draft');
  });
});
