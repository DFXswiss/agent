// U-WEB-ui-whiteboard-volume (ADR-086 section 1): a large board stays small in the DOM – the entries are a window
// (newest first, at most `MAX_ROWS`), memoized on their content, with the Markdown only near the viewport and further
// pages on demand; beside other content it reads and shows its ten newest entries with one link to all; the board
// selects only the whiteboard events of its scope; the dialog of a history shows the ten newest versions, its page
// every one, with diffs that are collapsed, built on demand, reduced to the changed hunks and clipped.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { uuid7 } from '../../src/core/encoding/ids';
import { createI18n } from '../../src/core/i18n';
import { ORG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import type { StoreState } from '../../src/core/store';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { type BoardLocation, orgBoard } from '../../src/core/whiteboards/location';
import type { BoardEntry, BoardItem, Version } from '../../src/core/whiteboards/project';
import { I18nProvider } from '../../src/ui/i18n';
import { CLIP_CHARS } from '../../src/ui/lists/Clipped';
import { resetNearViewport } from '../../src/ui/lists/near';
import { Board } from '../../src/ui/whiteboard/Board';
import { MAX_ROWS, PAGE, WINDOW } from '../../src/ui/whiteboard/BoardEntries';
import { entryAttributes, sameItem } from '../../src/ui/whiteboard/EntryItem';
import { readFrom, sameVersion, versionItems } from '../../src/ui/whiteboard/History';
import { LineDiff } from '../../src/ui/whiteboard/LineDiff';
import { VersionsPage } from '../../src/ui/whiteboard/VersionsPage';
import { selectBoardEvents } from '../../src/ui/whiteboard/select';
import { type BoardWorld, boardWorld } from '../core/whiteboards/world';
import { mount } from './chat-world';
import { readOn, toEnd } from './reach';

/** The admin's org board with no rows on the hub (`next`: an older page follows); entries are put into the store. */
async function board(next: string | null = null) {
  const w = await boardWorld();
  w.client.on('GET /v1/whiteboards', (_body, target) =>
    target.includes('before=') ? { entries: [], next_before: null } : { entries: [], next_before: next },
  );
  const location: BoardLocation = orgBoard(w.org);
  mount(w, [{ path: '/b', element: <Board location={location} /> }], '/b');
  // the load completed: events put from now on are newer than what the rows were checked against
  await screen.findByTestId('whiteboard.empty');
  return w;
}

/** A verified whiteboard event of the org board at `seq`. */
function event(w: BoardWorld, seq: number, kind: string, ref: string, body: unknown): EventEntry {
  const header = {
    id: uuid7(1_790_000_000_000 + seq),
    kind,
    org: w.org,
    scope: ORG,
    scope_id: w.org,
    wg: '',
    task: '',
    ref,
    author: w.ada.id,
    ts: '2026-11-21T12:00:05.000Z',
  };
  return {
    org: w.org,
    scopeId: w.org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body,
  };
}

const entries = (w: BoardWorld, count: number) =>
  Array.from({ length: count }, (_, index) =>
    event(w, index + 1, 'whiteboard.entry', `ref-${index + 1}`, { level: 'org', text: `Entry **${index + 1}**` }),
  );

const put = (w: BoardWorld, items: EventEntry[]) => act(() => putEvents(w.store, w.org, items));
const items = () => screen.queryAllByTestId('whiteboard.item');

describe('board window', () => {
  it('renders a window of a large board, newest first, and never more than the cap', async () => {
    const w = await board();
    put(w, entries(w, 500));
    const list = screen.getByTestId('whiteboard.list');
    expect(list).toHaveAttribute('data-total', '500');
    expect(items()).toHaveLength(WINDOW);
    expect(items()[0]).toHaveAttribute('data-entry', 'ref-500');
    readOn('whiteboard.list');
    expect(items()).toHaveLength(WINDOW + PAGE);
    readOn('whiteboard.list');
    expect(items()).toHaveLength(MAX_ROWS);
    expect(screen.getByTestId('whiteboard.list.newer')).toBeInTheDocument();
  });

  it('shows the ten newest entries beside other content, with one link that names the number of the hub', async () => {
    const w = await boardWorld();
    let total = 11;
    w.client.on('GET /v1/whiteboards', () => ({ entries: [], next_before: 'c1', total }));
    const location = orgBoard(w.org);
    mount(w, [{ path: '/b', element: <Board location={location} preview /> }], '/b');
    await screen.findByTestId('whiteboard.empty');
    put(w, entries(w, 12));
    expect(items()).toHaveLength(10);
    expect(items()[0]).toHaveAttribute('data-entry', 'ref-12');
    const all = screen.getByTestId('whiteboard.overview.show-all');
    expect(all).toHaveTextContent('Show all 11');
    expect(all).toHaveAttribute('href', `/o/${w.org}/whiteboard`);
    // entries newer than the number: it is read again after a moment, with no rows beyond one
    total = 12;
    await waitFor(() => expect(all).toHaveTextContent('Show all 12'), { timeout: 3000 });
    expect(w.client.of('GET /v1/whiteboards').map((call) => call.target.split('level=org&')[1])).toEqual([
      'limit=10&events=true',
      'limit=1',
    ]);
  });

  it('reads further pages of rows from the hub on demand and ten versions in the dialog', async () => {
    const w = await board('c1');
    put(w, entries(w, 3));
    expect(w.client.of('GET /v1/whiteboards')).toHaveLength(1);
    readOn('whiteboard.list');
    await waitFor(() => expect(screen.queryByTestId('whiteboard.list.older')).toBeNull());
    expect(w.client.of('GET /v1/whiteboards')[1]!.target).toContain('before=c1');
    w.client.on('GET /v1/whiteboards/ref-3/history', (_body, target) => ({
      events: [],
      next_before: target.includes('before=') ? null : 1,
      total: 14,
    }));
    fireEvent.click(within(items()[0]!).getByTestId('whiteboard.note.more'));
    fireEvent.click(within(items()[0]!).getByTestId('whiteboard.item.history'));
    const dialog = await screen.findByTestId('whiteboard.history');
    const all = await within(dialog).findByTestId('whiteboard.history.overview.show-all');
    expect(all).toHaveTextContent(/^Show all 14$/);
    expect(all).toHaveAttribute('href', `/o/${w.org}/whiteboard/ref-3/history`);
    expect(w.client.of('GET /v1/whiteboards/ref-3/history').map((call) => call.target)).toEqual([
      '/v1/whiteboards/ref-3/history?limit=10',
    ]);
  });

  it('shows the Markdown only once the entry comes near the viewport', async () => {
    const original = globalThis.IntersectionObserver;
    class Never {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    // the observer the tests before share is dropped
    resetNearViewport();
    globalThis.IntersectionObserver = Never as unknown as typeof IntersectionObserver;
    try {
      const w = await board();
      put(w, entries(w, 2));
      const text = within(items()[0]!).getByTestId('whiteboard.item.text');
      expect(within(text).getByTestId('list.placeholder')).toHaveTextContent('Entry **2**');
      expect(within(text).queryByTestId('markdown')).toBeNull();
    } finally {
      globalThis.IntersectionObserver = original;
      resetNearViewport();
    }
  });
});

/** A hundred versions of the entry `long` in the store. */
const long = (w: BoardWorld) => {
  const base = uuid7();
  put(w, [
    event(w, 1, 'whiteboard.entry', 'long', { level: 'org', text: 'v1' }),
    ...Array.from({ length: 99 }, (_, index) =>
      event(w, index + 2, 'whiteboard.edit', 'long', { text: `v${index + 2}`, base_event_id: base }),
    ),
  ]);
};

describe('history of an entry', () => {
  it('has every version on its page, read page by page', async () => {
    const w = await boardWorld();
    const location = orgBoard(w.org);
    let fail = true;
    w.client.on('GET /v1/whiteboards/long/history', (_body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return { events: [], next_before: target.includes('before=') ? null : 1 };
    });
    mount(w, [{ path: '/v', element: <VersionsPage location={location} entry="long" /> }], '/v');
    const failed = await screen.findByTestId('whiteboard.versions.failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('whiteboard.versions.failed.retry'));
    // an entry without any version
    await waitFor(() =>
      expect(screen.getByTestId('whiteboard.versions.empty')).toHaveTextContent('This entry is not available.'),
    );
    long(w);
    await waitFor(() => expect(screen.getAllByTestId('whiteboard.history.version').length).toBeGreaterThan(10));
    // the history alone is read, nothing of the board
    expect(w.client.of('GET /v1/whiteboards')).toEqual([]);
    const back = screen.getByTestId('whiteboard.versions.back');
    expect(back).toHaveAttribute('href', `/o/${w.org}/whiteboard`);
    expect(back).toHaveTextContent('Back to the whiteboard');
    // the end is watched once the page is settled
    await waitFor(() => toEnd('whiteboard.versions.rows'));
    await waitFor(() => readOn('whiteboard.versions.rows'));
    await waitFor(() =>
      expect(w.client.of('GET /v1/whiteboards/long/history').at(-1)!.target).toContain('limit=50&before=1'),
    );
  });

  it('says a failed further page above the versions read, reads it again, and finds the deletion by its name', async () => {
    const w = await boardWorld();
    const location = orgBoard(w.org);
    let fail = true;
    w.client.on('GET /v1/whiteboards/long/history', (_body, target) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      const before = query.get('before');
      if (fail && before !== null) throw new HubError('unavailable', 503);
      // the hub's page: the newest events below `before`, newest first
      const older = [...w.store.getState().events[w.org]!.entries.values()]
        .filter(({ scopeSeq }) => scopeSeq < Number(before ?? Infinity))
        .sort((a, b) => b.scopeSeq - a.scopeSeq);
      const page = older.slice(0, Number(query.get('limit')));
      return {
        events: page.map(({ scopeSeq, header }) => ({
          scope_seq: scopeSeq,
          received_at: '2026-11-21T12:00:06.000Z',
          event: { header, ct: 'AA', sig: 'AA' },
        })),
        next_before: older.length > page.length ? page.at(-1)!.scopeSeq : null,
        total: 101,
      };
    });
    long(w);
    put(w, [event(w, 101, 'whiteboard.delete', 'long', { base_event_id: uuid7() })]);
    mount(w, [{ path: '/v', element: <VersionsPage location={location} entry="long" /> }], '/v');
    const versions = () => screen.getAllByTestId('whiteboard.history.version');
    await waitFor(() => expect(versions().length).toBeGreaterThan(10));
    // the end is watched once the page is settled
    await waitFor(() => toEnd('whiteboard.versions.rows'));
    await waitFor(() => readOn('whiteboard.versions.rows'));
    const failed = await screen.findByTestId('whiteboard.versions.failed');
    expect(failed).toHaveTextContent('The versions could not be read');
    const total = () => screen.getByTestId('whiteboard.versions.rows').dataset.total;
    expect(total()).toBe('50');
    fail = false;
    fireEvent.click(within(failed).getByTestId('whiteboard.versions.failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('whiteboard.versions.failed')).toBeNull());
    await waitFor(() => expect(Number(total())).toBeGreaterThanOrEqual(100));
    // the page that failed, not the newest one
    const targets = w.client.of('GET /v1/whiteboards/long/history').map((call) => call.target.split('?')[1]);
    expect(targets.slice(0, 3)).toEqual(['limit=50', 'limit=50&before=52', 'limit=50&before=52']);
    // a version of that page is there now
    const search = (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } });
    search('v30');
    await waitFor(() => expect(versions()).toHaveLength(1));
    expect(within(versions()[0]!).getByTestId('whiteboard.history.action')).toHaveTextContent('Edited');
    // a deletion holds no text: it is found by what the row says
    search('deleted');
    await waitFor(() =>
      expect(within(versions()[0]!).getByTestId('whiteboard.history.action')).toHaveTextContent('Deleted'),
    );
    expect(versions()).toHaveLength(1);
    expect(within(versions()[0]!).getByTestId('whiteboard.history.action')).toHaveTextContent('Deleted');
  });

  it('renders the ten newest versions in the dialog with collapsed diffs built on demand', async () => {
    const w = await board();
    long(w);
    w.client.on(`GET /v1/whiteboards/long/history`, () => ({ events: [] }));
    fireEvent.click(within(items()[0]!).getByTestId('whiteboard.note.more'));
    fireEvent.click(within(items()[0]!).getByTestId('whiteboard.item.history'));
    const dialog = await screen.findByTestId('whiteboard.history');
    const versions = () => within(dialog).getAllByTestId('whiteboard.history.version');
    expect(versions()).toHaveLength(10);
    expect(within(dialog).getByTestId('whiteboard.history.overview.show-all')).toBeInTheDocument();
    expect(within(versions()[0]!).getByTestId('whiteboard.history.action')).toHaveTextContent('Edited');
    // no diff is built before it is expanded
    expect(within(dialog).queryByTestId('whiteboard.diff')).toBeNull();
    const toggle = await within(versions()[0]!).findByTestId('whiteboard.history.diff.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent('Show changes');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveTextContent('Hide changes');
    const diff = within(versions()[0]!).getByTestId('whiteboard.diff');
    expect(within(diff).getByTestId('whiteboard.diff.stats')).toHaveTextContent('+1 / −1 lines');
    expect(
      within(diff)
        .getAllByTestId('whiteboard.diff.line')
        .map((line) => line.textContent),
    ).toEqual(['@@ -1,1 +1,1 @@', '− v99', '+ v100']);
    fireEvent.click(toggle);
    expect(within(dialog).queryByTestId('whiteboard.diff')).toBeNull();
  });

  it('says of a version whose predecessor is not read that it is not, and compares it with nothing', async () => {
    const w = await board();
    long(w);
    // the ten newest versions are read: the oldest of them has its predecessor on the next page
    w.client.on(`GET /v1/whiteboards/long/history`, () => ({ events: [], next_before: 91, total: 100 }));
    fireEvent.click(within(items()[0]!).getByTestId('whiteboard.note.more'));
    fireEvent.click(within(items()[0]!).getByTestId('whiteboard.item.history'));
    const dialog = await screen.findByTestId('whiteboard.history');
    expect(await within(dialog).findByText('Show all 100')).toBeInTheDocument();
    const versions = within(dialog).getAllByTestId('whiteboard.history.version');
    expect(versions).toHaveLength(10);
    expect(within(dialog).getAllByTestId('whiteboard.history.diff.toggle')).toHaveLength(9);
    expect(within(versions[9]!).getByTestId('whiteboard.history.diff.unread')).toHaveTextContent(
      'The version before this one is not read yet.',
    );
  });
});

describe('line diff', () => {
  const show = (before: string, after: string) =>
    render(
      <I18nProvider value={createI18n('en')}>
        <LineDiff before={before} after={after} />
      </I18nProvider>,
    );

  it('shows only the changed hunks with three lines of context', () => {
    const lines = (change: string) =>
      Array.from({ length: 100 }, (_, index) => (index === 49 ? change : `line ${index + 1}`)).join('\n');
    show(lines('old'), lines('new'));
    const shown = screen.getAllByTestId('whiteboard.diff.line');
    expect(shown.map((line) => line.dataset.op)).toEqual([
      'hunk',
      'same',
      'same',
      'same',
      'del',
      'add',
      'same',
      'same',
      'same',
    ]);
    expect(screen.queryByTestId('whiteboard.diff.more')).toBeNull();
  });

  it('says when no line changed', () => {
    show('same', 'same');
    expect(screen.getByTestId('whiteboard.diff.none')).toHaveTextContent('No lines changed.');
    expect(screen.queryByTestId('whiteboard.diff.line')).toBeNull();
  });

  it('clips a very long line with "Show more" and "Download"', () => {
    show('short', 'x'.repeat(CLIP_CHARS * 2));
    const text = screen
      .getAllByTestId('whiteboard.diff.line')
      .map((line) => line.textContent)
      .join('\n');
    expect(text).toHaveLength(CLIP_CHARS);
    expect(screen.getByTestId('whiteboard.diff.download')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('whiteboard.diff.more'));
    expect(screen.getAllByTestId('whiteboard.diff.line').at(-1)!.textContent!.length).toBeGreaterThan(CLIP_CHARS);
  });
});

describe('rows and selector', () => {
  const entry: BoardEntry = {
    type: 'entry',
    key: 'ea',
    id: 'a',
    seq: 1,
    author: 'u',
    createdAt: 1,
    updatedAt: 1,
    text: 'x',
    edited: false,
    deleted: false,
    latestEventId: 'e1',
    versions: [],
  };
  const neutral: BoardItem = { type: 'unverifiable', key: 'n2', seq: 2, code: 'c', ref: 'r' };
  const missing: BoardItem = { type: 'missing', key: 'pa', seq: 3, ref: 'a' };

  it('compares rows on their content', () => {
    expect(sameItem(entry, { ...entry, versions: [] })).toBe(true);
    for (const change of [
      { type: 'locked' as const },
      { key: 'eb' },
      { seq: 9 },
      { text: 'y' },
      { author: 'v' },
      { updatedAt: 2 },
      { edited: true },
      { deleted: true },
      { latestEventId: 'e2' },
    ])
      expect(sameItem(entry, { ...entry, ...change } as BoardItem)).toBe(false);
    expect(sameItem(neutral, { ...neutral })).toBe(true);
    expect(sameItem(neutral, { ...neutral, code: 'd' })).toBe(false);
    expect(sameItem(neutral, { ...neutral, ref: 'q' })).toBe(false);
    expect(sameItem(missing, { ...missing })).toBe(true);
    expect(sameItem(missing, { ...missing, ref: 'b' })).toBe(false);
  });

  it('puts the test hooks and the look on the row', () => {
    expect(entryAttributes(entry)).toMatchObject({ 'data-type': 'entry', 'data-entry': 'a' });
    expect(entryAttributes({ ...entry, deleted: true }).className).toContain('bg-gray-50');
    expect(entryAttributes(neutral)).toMatchObject({ 'data-type': 'unverifiable', 'data-code': 'c' });
    expect(entryAttributes(missing)).not.toHaveProperty('data-code');
  });

  it('pairs versions with the text before them, newest first', () => {
    const version = (eventId: string, text: string | null, base: string | null = null): Version => ({
      eventId,
      seq: Number(eventId),
      kind: 'whiteboard.edit',
      author: 'u',
      at: 1,
      text,
      base,
    });
    const built = versionItems([version('1', 'a'), version('2', 'b'), version('3', null)]);
    expect(built.map((item) => [item.version.eventId, item.before])).toEqual([
      ['3', 'b'],
      ['2', 'a'],
      ['1', ''],
    ]);
    // a version after one without a text is compared with nothing
    expect(versionItems([version('1', null), version('2', 'b')])[0]!.before).toBe('');
    const texts = (from: number, versions: Version[]) =>
      versionItems(versions, from).map((item) => [item.version.eventId, item.before]);
    const read = [version('1', 'a'), version('4', 'b', '1'), version('6', 'c', '5')];
    // a page is read from 4 on: the older version waits for its page, the oldest of the page has no text before it
    expect(texts(4, read)).toEqual([
      ['6', 'b'],
      ['4', null],
    ]);
    // no page is read: only a version that names the one before it as its base has a text before it
    expect(texts(Infinity, read)).toEqual([
      ['6', null],
      ['4', 'a'],
      ['1', null],
    ]);
    const created: Version = { ...version('1', 'a'), kind: 'whiteboard.entry' };
    expect(texts(Infinity, [created])).toEqual([['1', '']]);
    expect(texts(1, [created])).toEqual([['1', '']]);
    expect(readFrom(null)).toBe(Infinity);
    const load = { status: 'ready', code: null, next: null, total: null } as const;
    expect(readFrom(load)).toBe(0);
    expect(readFrom({ ...load, next: 4 })).toBe(4);
    expect(readFrom({ ...load, status: 'loading' })).toBe(Infinity);
    const [first] = built;
    expect(sameVersion(first!, { ...first!, version: { ...first!.version } })).toBe(true);
    expect(sameVersion(first!, { ...first!, before: 'x' })).toBe(false);
    for (const change of [{ eventId: '9' }, { kind: 'x' }, { author: 'v' }, { at: 2 }, { text: 'z' }])
      expect(sameVersion(first!, { ...first!, version: { ...first!.version, ...change } })).toBe(false);
  });

  it('selects only the whiteboard events of the scope and keeps them while they are unchanged', () => {
    const select = selectBoardEvents('s');
    const stateOf = (entries: Map<number, EventEntry> | null) =>
      ({ events: entries === null ? {} : { s: { entries } } }) as unknown as StoreState;
    const kind = (seq: number, value: string): EventEntry =>
      ({
        scopeSeq: seq,
        header: null,
        event: { header: { kind: value } },
        status: 'pending',
      }) as unknown as EventEntry;
    expect(select(stateOf(null))).toBeUndefined();
    const board = kind(1, 'whiteboard.entry');
    const first = select(stateOf(new Map([[1, board]])));
    expect([...first!.entries.keys()]).toEqual([1]);
    // a chat event in the scope (a new scope object, the same whiteboard events): the same result
    const scope = new Map([
      [1, board],
      [2, kind(2, 'session.output')],
    ]);
    const state = stateOf(scope);
    expect(select(state)).toBe(first);
    // the same scope object again: not even scanned
    expect(select(state)).toBe(first);
    // a new whiteboard event or a changed one: a new result
    const added = select(stateOf(new Map([...scope, [3, kind(3, 'whiteboard.edit')]])));
    expect(added).not.toBe(first);
    expect([...added!.entries.keys()]).toEqual([1, 3]);
    const changed = select(
      stateOf(
        new Map([
          [1, kind(1, 'whiteboard.entry')],
          [3, added!.entries.get(3)!],
        ]),
      ),
    );
    expect(changed).not.toBe(added);
    expect(select(stateOf(null))).toBeUndefined();
  });
});
