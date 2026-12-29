// U-WEB-ui-whiteboard: the boards in jsdom against the core board world (real reader, scriptable client): the org and
// workgroup screens with their level bar, loading and not-found states, create/edit/delete with their failures, the
// reader without controls, neutral rows, paging, load errors, the history drawer with the line diff, the task tab.
// The volume cases (windows, paging on demand, hunks, clipping, the selector) are in `whiteboard-volume.test.tsx`.
// The Playwright specs (`e2e/whiteboard.spec.ts`, `e2e/devices/whiteboard-task.spec.ts`) run them against the hub.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import type { EventEntry } from '../../src/core/store/slices/events';
import { putEvents } from '../../src/core/store/slices/events';
import { orgEntry } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { boardPath, orgBoard, taskBoard, wgBoard } from '../../src/core/whiteboards/location';
import { BoardScreen } from '../../src/ui/screens/task/BoardScreen';
import { VersionsScreen } from '../../src/ui/screens/whiteboard/VersionsScreen';
import { WhiteboardScreen } from '../../src/ui/screens/whiteboard/WhiteboardScreen';
import { WhiteboardTab } from '../../src/ui/task-tabs/whiteboard/WhiteboardTab';
import { Time } from '../../src/ui/whiteboard/Time';
import { boardEvent, type BoardWorld, boardWorld, deliver, entryId } from '../core/whiteboards/world';
import { taskRow } from '../core/tasks/world';
import { mount, TASK } from './chat-world';
import { readOn } from './reach';

const ROUTES = [
  { path: '/o/:org/whiteboard', element: <WhiteboardScreen /> },
  { path: '/o/:org/w/:wg/whiteboard', element: <WhiteboardScreen /> },
];

/** Positions of accepted writes (shared, so that a re-served client never repeats one). */
let seq = 100;

/** The list returns `rows`; writes are accepted. */
function serve(w: BoardWorld, rows: unknown[] = [], nextBefore: string | null = null) {
  w.client.on('GET /v1/whiteboards', () => ({ entries: rows, next_before: nextBefore }));
  w.client.on('POST /v1/events', () => {
    seq += 1;
    return { results: [{ scope_seq: seq }] };
  });
}

async function orgScreen(options: { member?: boolean } = {}) {
  const w = await boardWorld(options);
  serve(w);
  const mounted = mount(w, ROUTES, `/o/${w.org}/whiteboard`);
  await screen.findByTestId('whiteboard.screen');
  return { w, ...mounted };
}

const items = () => screen.queryAllByTestId('whiteboard.item');

/** An action of a note: History, Edit and Delete are in the note's row menu (the design's sticky note). */
const menuItem = (entry: HTMLElement, id: string) => {
  fireEvent.click(within(entry).getByTestId('whiteboard.note.more'));
  return within(entry).getByTestId(id);
};

describe('org board', () => {
  it('creates, edits, deletes and shows the history as the admin', async () => {
    const { w } = await orgScreen();
    expect(screen.getByTestId('whiteboard.title')).toHaveTextContent('Organization whiteboard');
    expect(await screen.findByTestId('whiteboard.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('whiteboard.readonly')).toBeNull();
    // create in the inline "New entry" (no Cancel): save is disabled while empty, with notify
    expect(screen.getByTestId('whiteboard.create')).toHaveTextContent('New entry');
    expect(screen.queryByTestId('whiteboard.editor.cancel')).toBeNull();
    expect(screen.getByTestId('whiteboard.editor.save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('whiteboard.editor.text'), { target: { value: 'First *note*' } });
    fireEvent.click(screen.getByTestId('whiteboard.editor.notify'));
    fireEvent.click(screen.getByTestId('whiteboard.editor.save'));
    const entry = await screen.findByTestId('whiteboard.item');
    // the entries read on while they are scrolled: the editor stands above them
    expect(screen.getByTestId('whiteboard.create').compareDocumentPosition(entry)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    await waitFor(() => expect(within(entry).getByTestId('markdown')).toHaveTextContent('First note'));
    const sent = w.client.of('POST /v1/events')[0]!.body as { events: { notify?: boolean }[] };
    expect(sent.events[0]!.notify).toBe(true);
    expect(within(entry).getByTestId('whiteboard.item.author')).toHaveTextContent('Name not known yet');
    // the inline form is empty again for the next entry
    expect(screen.getByTestId('whiteboard.editor.text')).toHaveValue('');
    // edit: a failure keeps the editor with the message, then the edit succeeds
    fireEvent.click(menuItem(entry, 'whiteboard.item.edit'));
    expect(within(entry).queryByTestId('whiteboard.editor.notify')).toBeNull();
    fireEvent.click(within(entry).getByTestId('whiteboard.editor.cancel'));
    fireEvent.click(menuItem(entry, 'whiteboard.item.edit'));
    expect(within(entry).getByTestId('whiteboard.editor.text')).toHaveValue('First *note*');
    w.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(within(entry).getByTestId('whiteboard.editor.text'), { target: { value: 'Second' } });
    fireEvent.click(within(entry).getByTestId('whiteboard.editor.save'));
    expect(await within(entry).findByTestId('whiteboard.editor.error')).toHaveAttribute('data-code', 'forbidden');
    // the task of a running review of a release takes no words, and the refusal says so
    w.client.on('POST /v1/events', () => {
      throw new HubError('conflict', 409, { reason: 'release_review_running' });
    });
    fireEvent.click(within(entry).getByTestId('whiteboard.editor.save'));
    expect(
      await within(entry).findByText(/^This task is a review of a release that is still running\./),
    ).toHaveAttribute('data-code', 'conflict');
    serve(w);
    fireEvent.click(within(entry).getByTestId('whiteboard.editor.save'));
    await waitFor(() => expect(within(entry).getByTestId('whiteboard.item.edited')).toBeInTheDocument());
    // delete: cancel, a failure, then the delete
    fireEvent.click(menuItem(entry, 'whiteboard.item.delete'));
    fireEvent.click(within(entry).getByTestId('whiteboard.item.delete.cancel'));
    fireEvent.click(menuItem(entry, 'whiteboard.item.delete'));
    w.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(within(entry).getByTestId('whiteboard.item.delete.confirm'));
    expect(await within(entry).findByTestId('whiteboard.item.delete.error')).toBeInTheDocument();
    serve(w);
    fireEvent.click(within(entry).getByTestId('whiteboard.item.delete.confirm'));
    expect(await within(entry).findByTestId('whiteboard.item.deleted')).toBeInTheDocument();
    // a deleted entry keeps only its history in the menu
    fireEvent.click(menuItem(entry, 'whiteboard.item.history'));
    expect(screen.queryByTestId('whiteboard.item.edit')).toBeNull();
    // history: three versions newest first; the history load failed (unknown route), the versions are shown anyway
    const dialog = await screen.findByTestId('whiteboard.history');
    expect(within(dialog).getAllByTestId('whiteboard.history.version')).toHaveLength(3);
    expect(
      within(dialog)
        .getAllByTestId('whiteboard.history.action')
        .map((node) => node.textContent),
    ).toEqual(['Deleted', 'Edited', 'Created']);
    expect(await within(dialog).findByTestId('whiteboard.history.error')).toBeInTheDocument();
    // while an event of the entry is re-read (pending), the drawer stays open with the last known versions
    const creating = [...w.store.getState().events[w.org]!.entries.values()].find(
      (item) => item.header?.kind === 'whiteboard.entry',
    )!;
    act(() => putEvents(w.store, w.org, [{ ...creating, status: 'pending', header: null, body: null }]));
    expect(screen.getByTestId('whiteboard.history')).toBeInTheDocument();
    expect(within(dialog).getAllByTestId('whiteboard.history.version')).toHaveLength(3);
    act(() => putEvents(w.store, w.org, [creating]));
    // the diffs are collapsed until expanded
    expect(within(dialog).queryByTestId('whiteboard.diff')).toBeNull();
    for (const toggle of within(dialog).getAllByTestId('whiteboard.history.diff.toggle')) fireEvent.click(toggle);
    const stats = within(dialog)
      .getAllByTestId('whiteboard.diff.stats')
      .map((node) => node.textContent);
    expect(stats).toEqual(['+0 / −1 lines', '+1 / −1 lines', '+1 / −0 lines']);
    fireEvent.click(within(dialog).getByTestId('whiteboard.history.close'));
    expect(screen.queryByTestId('whiteboard.history')).toBeNull();
  });

  it('shows a member the board without controls and names authors from their profiles', async () => {
    const { w } = await orgScreen({ member: true });
    expect(await screen.findByTestId('whiteboard.readonly')).toHaveTextContent('You have read access.');
    expect(screen.queryByTestId('whiteboard.create')).toBeNull();
    const board = orgBoard(w.org);
    await act(async () => {
      await deliver(w, board, [
        await boardEvent(w, board, 'member.profile', w.ada.id, { display_name: 'Ada' }),
        await boardEvent(w, board, 'whiteboard.entry', await entryId('m'), { level: 'org', text: 'Hi' }),
      ]);
    });
    const entry = await screen.findByTestId('whiteboard.item');
    expect(within(entry).getByTestId('whiteboard.item.author')).toHaveTextContent('Ada');
    expect(menuItem(entry, 'whiteboard.item.history')).toBeInTheDocument();
    expect(within(entry).queryByTestId('whiteboard.item.edit')).toBeNull();
  });

  it('shows neutral rows, placeholders, paging and load errors', async () => {
    const w = await boardWorld();
    const board = orgBoard(w.org);
    let rows: unknown[] = [];
    w.client.on('GET /v1/whiteboards', () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, ROUTES, `/o/${w.org}/whiteboard`);
    expect(await screen.findByTestId('whiteboard.error')).toHaveTextContent(/./);
    const row = (entry: string) => ({
      entry_id: entry,
      org_id: w.org,
      level: 'org',
      wg_id: null,
      task_id: null,
      author_id: w.ada.id,
      created_at: '2026-11-21T12:00:00.000Z',
      updated_at: '2026-11-21T12:00:00.000Z',
      deleted: false,
      latest_event: { scope_id: w.org, scope_seq: 50 },
      events: [],
    });
    rows = [row('gone')];
    w.client.on('GET /v1/whiteboards', (_body, target) =>
      target.includes('before=')
        ? { entries: [row('older')], next_before: null }
        : { entries: rows, next_before: 'next' },
    );
    // the first page of rows, the older one on demand
    fireEvent.click(within(screen.getByTestId('whiteboard.error')).getByRole('button'));
    await waitFor(() => expect(screen.queryByTestId('whiteboard.error')).toBeNull());
    await waitFor(() => expect(items().map((item) => item.dataset.type)).toEqual(['missing']));
    readOn('whiteboard.list');
    await waitFor(() => expect(items().map((item) => item.dataset.type)).toEqual(['missing', 'missing']));
    expect(screen.queryByTestId('whiteboard.list.older')).toBeNull();
    expect(items()[0]).toHaveTextContent('This entry is not available.');
    // an unverifiable and a locked event
    const raw = (seq: number, status: 'unverifiable' | 'locked', code: string | null): EventEntry => ({
      org: w.org,
      scopeId: w.org,
      scopeSeq: seq,
      receivedAt: null,
      event: { header: { kind: 'whiteboard.entry', org: w.org, scope: 'org', scope_id: w.org, task: '', ref: '' } },
      status,
      code,
      header: null,
      body: null,
    });
    act(() =>
      putEvents(w.store, w.org, [
        raw(60, 'unverifiable', 'author_not_writer'),
        raw(61, 'locked', null),
        raw(62, 'unverifiable', null),
      ]),
    );
    const neutral = items().filter((item) => item.dataset.type !== 'missing');
    expect(neutral.map((item) => [item.dataset.type, item.dataset.code])).toEqual([
      ['unverifiable', 'unverifiable'],
      ['locked', undefined],
      ['unverifiable', 'author_not_writer'],
    ]);
    expect(neutral[2]).toHaveTextContent('Unverifiable item (error code: author_not_writer)');
    expect(board.level).toBe('org');
  });

  it('names the number of the entries as the hub counts them, and no exact one beyond its bound', async () => {
    const w = await boardWorld();
    let total = 3;
    w.client.on('GET /v1/whiteboards', () => ({ entries: [], next_before: null, total }));
    mount(w, ROUTES, `/o/${w.org}/whiteboard`);
    expect(await screen.findByTestId('whiteboard.count')).toHaveTextContent(/^3$/);
    cleanup();
    total = 10_001;
    mount(w, ROUTES, `/o/${w.org}/whiteboard`);
    await waitFor(() => expect(screen.getByTestId('whiteboard.count')).toHaveTextContent(/^more than 10,000$/));
  });
});

describe('workgroup screen', () => {
  it('lists the readable workgroups and shows a workgroup board', async () => {
    const w = await boardWorld({ member: true });
    serve(w);
    const { router } = mount(w, ROUTES, `/o/${w.org}/w/${w.research}/whiteboard`);
    expect(await screen.findByTestId('whiteboard.title')).toHaveTextContent('Whiteboard of Workgroup');
    const levels = screen.getAllByTestId('whiteboard.level');
    expect(levels.map((level) => level.dataset.level)).toEqual(['org', w.wg, w.research]);
    // each level a touch target of 44 px below md, the segmented control's 36 px from md (06-web.md section 12.3a)
    for (const level of levels) {
      expect(level.className.split(' ')).toEqual(expect.arrayContaining(['min-h-11', 'md:min-h-9']));
    }
    expect(screen.getByTestId('whiteboard.readonly')).toBeInTheDocument();
    fireEvent.click(levels[1]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${w.org}/w/${w.wg}/whiteboard`));
    expect(await screen.findByTestId('whiteboard.create')).toBeInTheDocument();
    expect(screen.getByTestId('whiteboard.board')).toHaveAttribute('data-level', 'workgroup');
    expect(wgBoard(w.org, w.wg).level).toBe('workgroup');
  });

  it('is not found without read access and loading without a verified log', async () => {
    const w = await boardWorld({ member: true });
    serve(w);
    mount(w, ROUTES, `/o/${w.org}/w/0190f000-0000-7000-8000-00000000abcd/whiteboard`);
    expect(await screen.findByTestId('whiteboard.not-found')).toBeInTheDocument();
    act(() =>
      w.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [w.org]: { ...orgEntry(orgs, w.org), log: null } },
      })),
    );
    expect(await screen.findByTestId('whiteboard.loading')).toBeInTheDocument();
  });
});

describe('the page of the versions of an entry', () => {
  const VERSIONS = [
    { path: '/o/:org/whiteboard/:entry/history', element: <VersionsScreen /> },
    { path: '/o/:org/w/:wg/whiteboard/:entry/history', element: <VersionsScreen /> },
  ];

  it('shows them of an entry of the organization and of a workgroup, each with the way back to its board', async () => {
    const w = await boardWorld({ member: true });
    for (const board of [orgBoard(w.org), wgBoard(w.org, w.research)]) {
      const entry = await entryId(board.level);
      const created = await boardEvent(w, board, 'whiteboard.entry', entry, { level: board.level, text: 'First' });
      const events = await deliver(w, board, [created]);
      w.client.on(`GET /v1/whiteboards/${entry}/history`, () => ({ events, next_before: null, total: 1 }));
      mount(w, VERSIONS, `${boardPath(board)}/${entry}/history`);
      const version = await screen.findByTestId('whiteboard.history.version');
      expect(within(version).getByTestId('whiteboard.history.action')).toHaveTextContent('Created');
      expect(screen.getByTestId('whiteboard.versions.back')).toHaveAttribute('href', boardPath(board));
      await waitFor(() => expect(w.client.of(`GET /v1/whiteboards/${entry}/history`)).toHaveLength(1));
      cleanup();
    }
  });

  it('is not found on a board without read access and loading without a verified log, and reads nothing', async () => {
    const w = await boardWorld({ member: true });
    const entry = await entryId('elsewhere');
    mount(w, VERSIONS, `/o/${w.org}/w/0190f000-0000-7000-8000-00000000abcd/whiteboard/${entry}/history`);
    expect(await screen.findByTestId('whiteboard.not-found')).toHaveTextContent('This whiteboard was not found.');
    act(() =>
      w.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [w.org]: { ...orgEntry(orgs, w.org), log: null } },
      })),
    );
    expect(await screen.findByTestId('whiteboard.loading')).toHaveTextContent('Loading the whiteboard…');
    expect(w.client.of(`GET /v1/whiteboards/${entry}/history`)).toEqual([]);
  });
});

describe('task tab and time', () => {
  it('shows nothing without the task row', async () => {
    const w = await boardWorld();
    mount(w, [{ path: '/t', element: <WhiteboardTab orgId={w.org} taskId={TASK} /> }], '/t');
    await waitFor(() => expect(screen.queryByTestId('elsewhere')).toBeNull());
    expect(screen.queryByTestId('whiteboard.board')).toBeNull();
  });

  it('shows the task board of the task row', async () => {
    const w = await boardWorld();
    serve(w);
    putTasks(w.store, [taskRow(w) as TaskRow]);
    mount(w, [{ path: '/t', element: <WhiteboardTab orgId={w.org} taskId={TASK} /> }], '/t');
    expect(await screen.findByTestId('whiteboard.board')).toHaveAttribute('data-level', 'task');
    const read = new URL(w.client.of('GET /v1/whiteboards')[0]!.target, 'https://h');
    expect(read.searchParams.get('task')).toBe(TASK);
    expect(taskBoard(w.org, w.wg, TASK).task).toBe(TASK);
    // beside the other parts of the task the ten newest entries are read, the page of the board reads them all
    expect(read.searchParams.get('limit')).toBe('10');
    expect(w.client.of(`GET /v1/scopes/${w.wg}/events`)).toEqual([]);
    cleanup();
    mount(w, [{ path: '/o/:org/t/:task/whiteboard', element: <BoardScreen /> }], `/o/${w.org}/t/${TASK}/whiteboard`);
    expect(await screen.findByTestId('whiteboard.board')).toHaveAttribute('data-level', 'task');
    expect(screen.getByTestId('task.whiteboard.page.back')).toHaveAttribute(
      'href',
      `/o/${w.org}/t/${TASK}?tab=whiteboard`,
    );
    await waitFor(() => expect(w.client.of('GET /v1/whiteboards').at(-1)!.target).toContain('limit=50'));
  });

  it('shows no time without a usable one', async () => {
    const w = await boardWorld();
    mount(w, [{ path: '/', element: <Time at={0} testId="t" /> }], '/');
    await waitFor(() => expect(screen.queryByTestId('elsewhere')).toBeNull());
    expect(screen.queryByTestId('t')).toBeNull();
  });
});
