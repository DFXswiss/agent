// U-WEB-ui-org-lists (ADR-086 section 1, 06-web.md sections 7.1–7.4): the organization lists at volume – members,
// workgroups, devices, the open org and device invitations and the platform invitations render only their window
// (two pages at first, at most `MAX_ROWS`; the heavy member rows two pages, `MEMBER_MAX_ROWS`), a page that shows
// anything else as well shows the first ten with one link to the list page, and the rows' memo compares content
// (`sameValue`).
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { type Directory, EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import type { ListPage } from '../../src/core/org/pages';
import type { MemberRow } from '../../src/core/org/members';
import type { WorkgroupRow } from '../../src/core/org/workgroups';
import { MAX_ROWS, PAGE, sameValue } from '../../src/ui/screens/members/lists';
import { MEMBER_MAX_ROWS } from '../../src/ui/screens/members/AllMembersScreen';
import { MemberList } from '../../src/ui/screens/members/MemberTable';
import { usePagedList } from '../../src/ui/screens/members/usePagedList';
import { WorkgroupList } from '../../src/ui/screens/workgroups/WorkgroupsScreen';
import { toEnd } from './reach';
import { I18nProvider } from '../../src/ui/i18n';

// the default device line of a workgroup row reads the workgroup from the hub (KOR-41): counted, not sent
const placementReads = vi.hoisted(() => ({ count: 0 }));
vi.mock('../../src/ui/composer/DeviceChoice', () => ({
  useWorkgroupDevices: () => {
    placementReads.count += 1;
    return null;
  },
}));
vi.mock('../../src/ui/screens/devices/labels', () => ({ useDeviceNames: () => (id: string) => id }));

const COUNT = 600;
/** The DOM elements a whole page may hold (ADR-086 section 4, `web/e2e/volume/budget.ts`); one list stays below. */
const ELEMENT_BUDGET = 6000;
const ids = (prefix: string, count = COUNT) =>
  Array.from({ length: count }, (_, i) => `${prefix}${String(i).padStart(4, '0')}`);
const wgs = ids('wg', 20);
const names = new Map(wgs.map((wg, i) => [wg, `Group ${i}`]));
const directory: Directory = { ...EMPTY_DIRECTORY, workgroups: names };

function show(node: ReactNode) {
  return render(
    <I18nProvider value={createI18n('en')}>
      <MemoryRouter>{node}</MemoryRouter>
    </I18nProvider>,
  );
}

const member = (id: string, i: number): MemberRow => ({
  id,
  name: `Member ${i}`,
  role: i === 0 ? 'admin' : 'member',
  access: wgs.map((wg, n) => ({ wg, access: 'read', isDefault: n === 0, inherited: false })),
  isMe: i === 0,
  lastAdmin: i === 0,
  joinedSeq: i + 1,
  nameSource: { source: 'own', by: null },
});

describe('organization lists at volume', () => {
  // jsdom has no layout: "Jump to the newest" scrolls nowhere
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('shows the first ten of 600 members in the card table, ordered out of all of them', () => {
    const onOpen = vi.fn();
    show(<MemberList rows={ids('u').map(member)} admin directory={directory} onOpen={onOpen} allTo="/all" />);
    const items = () => screen.getAllByTestId('members.item');
    // the list page renders heavy rows: its window is two pages, below the `MAX_ROWS` of a plain list (KOR-35)
    expect(MEMBER_MAX_ROWS).toBe(2 * PAGE);
    expect(MEMBER_MAX_ROWS).toBeLessThan(MAX_ROWS);
    expect(items()).toHaveLength(10);
    expect(screen.getByTestId('members.list').querySelectorAll('*').length).toBeLessThan(ELEMENT_BUDGET);
    // one link to every member; without the hub's number it has none, never the number of the rows
    const link = screen.getByTestId('members.first.show-all');
    expect(link).toHaveAttribute('href', '/all');
    expect(link).not.toHaveAttribute('data-total');
    const first = items()[0]!;
    expect(first).toHaveAttribute('data-member', 'u0000');
    // the sort arrow of the name orders all rows; a second click turns the order round
    const sort = screen.getAllByTestId('members.list.sort').find((button) => button.dataset.column === 'name')!;
    fireEvent.click(sort);
    fireEvent.click(sort);
    expect(items()[0]).toHaveAttribute('data-member', `u${String(COUNT - 1).padStart(4, '0')}`);
    fireEvent.click(sort);
    // 20 workgroups: one quiet line; every explicit access but the default one can be removed from the row menu
    expect(within(items()[0]!).getByTestId('members.item.access')).toHaveTextContent('Group 19 Read');
    fireEvent.click(within(items()[0]!).getByTestId('members.item.menu.more'));
    expect(within(items()[0]!).getAllByTestId('members.item.ungrant')).toHaveLength(wgs.length - 1);
    fireEvent.click(within(items()[0]!).getAllByTestId('members.item.ungrant').at(-1)!);
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ kind: 'ungrant', wg: wgs.at(-1) }));
  });

  it('names the number of the hub in the link to every member', () => {
    const rows = ids('u', 11).map(member);
    show(<MemberList rows={rows} admin directory={directory} onOpen={vi.fn()} allTo="/all" total={12} />);
    expect(screen.getByTestId('members.first.show-all')).toHaveTextContent('Show all 12');
  });

  it('shows no link while ten members are all of them', () => {
    show(<MemberList rows={ids('u', 10).map(member)} admin directory={directory} onOpen={vi.fn()} allTo="/all" />);
    expect(screen.getAllByTestId('members.item')).toHaveLength(10);
    expect(screen.queryByTestId('members.first.show-all')).toBeNull();
  });

  it('says that there is no member and asks for the figures of nobody', () => {
    const onShown = vi.fn();
    show(<MemberList rows={[]} admin directory={directory} onOpen={vi.fn()} allTo="/all" onShown={onShown} />);
    expect(screen.getByTestId('members.list.card')).toHaveTextContent('No members yet.');
    expect(onShown.mock.calls).toEqual([[[]]]);
  });

  it("shows the hub's waiting tasks per member as it counts them, nothing added up", () => {
    const rows = ids('u', 2).map(member);
    const none = { working: 0, pending: 0, unknown: 0, noagent: 0, done: 0 };
    const states = (waiting: number, merge: number) => ({ merge, waiting, ...none });
    const people = {
      order: ['u0001'],
      counts: new Map([['u0001', { open: 5, active: 1, byWorkState: states(2, 1) }]]),
      complete: true,
      workStates: true as const,
    };
    show(<MemberList rows={rows} admin={false} directory={directory} onOpen={vi.fn()} people={people} allTo="/all" />);
    // `by_work_state.waiting` alone (the merge state is not added); open and running are the hub's `open` and `active`
    expect(screen.getAllByTestId('members.item.waiting').map((cell) => cell.textContent)).toEqual([
      '0 waiting',
      '2 waiting',
    ]);
    expect(screen.getAllByTestId('members.item.open').map((cell) => cell.textContent)).toEqual(['0 open', '5 open']);
    expect(screen.getAllByTestId('members.item.running').map((cell) => cell.textContent)).toEqual([
      '0 running agents',
      '1 running agents',
    ]);
    // the prototype's order and words: Open tasks, Waiting, Running agents
    const heads = screen.getAllByTestId('members.list.sort');
    const named = (column: string) => heads.find((button) => button.dataset.column === column)!;
    expect(heads.map((button) => button.dataset.column).slice(2, 5)).toEqual(['open', 'waiting', 'running']);
    expect(named('open')).toHaveTextContent('Open tasks');
    expect(named('waiting')).toHaveTextContent('Waiting');
    expect(named('running')).toHaveTextContent('Running agents');
  });

  it("shows the hub's open tasks and running agents per member, sortable, a member without tasks with 0", () => {
    const rows = ids('u', 3).map(member);
    const people = {
      order: ['u0001', 'u0002'],
      counts: new Map([
        ['u0001', { open: 4, active: 1 }],
        ['u0002', { open: 7, active: 3 }],
      ]),
      complete: true,
    };
    show(<MemberList rows={rows} admin={false} directory={directory} onOpen={vi.fn()} people={people} allTo="/all" />);
    const open = () => screen.getAllByTestId('members.item.open').map((cell) => cell.textContent);
    expect(open()).toEqual(['0 open', '4 open', '7 open']);
    expect(screen.getAllByTestId('members.item.running').map((cell) => cell.textContent)).toEqual([
      '0 running agents',
      '1 running agents',
      '3 running agents',
    ]);
    // a hub without the task states per person counts no waiting tasks: no column "Waiting"
    expect(screen.queryByTestId('members.item.waiting')).toBeNull();
    // a column of numbers orders the largest first
    fireEvent.click(screen.getAllByTestId('members.list.sort').find((button) => button.dataset.column === 'open')!);
    expect(open()).toEqual(['7 open', '4 open', '0 open']);
    // without admin rights the menu holds only "Copy ID"
    fireEvent.click(within(screen.getAllByTestId('members.item')[0]!).getByTestId('members.item.menu.more'));
    expect(within(screen.getByTestId('members.item.menu.menu')).getAllByRole('menuitem')).toHaveLength(1);
  });

  it('renders at most the window of 600 workgroups', () => {
    const rows = ids('w').map((id, i): WorkgroupRow => ({
      id,
      name: null,
      isDefault: i === 0,
      archived: false,
      myAccess: 'write',
      devices: [],
    }));
    show(<WorkgroupList org="o" rows={rows} admin writable={() => false} version={0} onOpen={() => undefined} />);
    // the list page: two pages at first, further ones as it is scrolled, never more than its window
    expect(screen.getAllByTestId('workgroups.item')).toHaveLength(50);
    expect(screen.getByTestId('workgroups.screen.count')).toHaveTextContent('600');
    toEnd('workgroups.screen.rows');
    expect(screen.getAllByTestId('workgroups.item')).toHaveLength(200);
    // only rendered rows read their default device (never one read per workgroup of the org)
    expect(placementReads.count).toBeGreaterThan(0);
    expect(new Set(screen.getAllByTestId('workgroups.item').map((row) => row.dataset.wg)).size).toBe(200);
  });

  it('compares row content for the memo', () => {
    const map = new Map([['a', 'b']]);
    const fn = () => undefined;
    expect(
      sameValue({ row: { id: 'x', list: [1, 2] }, names: map, fn }, { row: { id: 'x', list: [1, 2] }, names: map, fn }),
    ).toBe(true);
    expect(sameValue({ list: [1, 2] }, { list: [1, 3] })).toBe(false);
    expect(sameValue({ a: 1 }, { a: 1, b: 2 })).toBe(false);
    expect(sameValue({ a: 1 }, { b: 1 })).toBe(false);
    expect(sameValue({ a: null }, { a: {} })).toBe(false);
    expect(sameValue({ a: {} }, { a: null })).toBe(false);
    expect(sameValue('x', 'y')).toBe(false);
    expect(sameValue({ fn }, { fn: () => undefined })).toBe(false);
    // maps are compared by identity only (one selector per list delivers the same map)
    expect(sameValue(map, new Map(map))).toBe(false);
    expect(sameValue({}, map)).toBe(false);
  });
});

describe('a hub list read page by page', () => {
  const id = (row: string) => row;

  it('says that the next entries failed only after a failed further page, never after a failed re-read', async () => {
    let fail = false;
    const read = async (before: string | null): Promise<ListPage<string>> => {
      if (fail) throw new HubError('unavailable', 503);
      return { rows: [before ?? 'first'], nextBefore: before === null ? 'second' : null, truncated: false };
    };
    const { result, rerender } = renderHook(({ version }) => usePagedList(read, id, version), {
      initialProps: { version: 0 },
    });
    await waitFor(() => expect(result.current.rows).toEqual(['first']));
    // the re-read of a change fails: the page says so, the end of the list does not
    fail = true;
    rerender({ version: 1 });
    await waitFor(() => expect(result.current.code).toBe('unavailable'));
    expect(result.current.rows).toEqual(['first']);
    expect(result.current.paging).toMatchObject({ hasMore: true, failed: false });
    // a further page that fails is said at the end of the list, until a read brings entries again
    act(() => result.current.paging.loadMore());
    await waitFor(() => expect(result.current.paging).toMatchObject({ failed: true, loading: false }));
    fail = false;
    act(() => result.current.paging.loadMore());
    await waitFor(() => expect(result.current.rows).toEqual(['first', 'second']));
    expect(result.current.code).toBeNull();
    expect(result.current.paging).toMatchObject({ hasMore: false, failed: false });
  });

  it('reads the list from its beginning when the hub refused the cursor of the next page', async () => {
    // the cursors belong to the view of `epoch`: a hub of another one refuses them with 400
    let epoch = 'a';
    const read = vi.fn(async (before: string | null): Promise<ListPage<string>> => {
      if (before === null) return { rows: ['first'], nextBefore: `${epoch}2`, truncated: false };
      if (!before.startsWith(epoch)) throw new HubError('request_invalid', 400);
      return { rows: ['second'], nextBefore: null, truncated: false };
    });
    const { result } = renderHook(() => usePagedList(read, id, 0));
    await waitFor(() => expect(result.current.rows).toEqual(['first']));
    epoch = 'b';
    act(() => result.current.paging.loadMore());
    await waitFor(() => expect(result.current.paging.failed).toBe(true));
    // "Try again" does not send the refused cursor again: the rows stay, and the next page has a new cursor
    act(() => result.current.paging.loadMore());
    await waitFor(() => expect(result.current.paging).toMatchObject({ hasMore: true, failed: false }));
    expect(result.current).toMatchObject({ rows: ['first'], code: null });
    act(() => result.current.paging.loadMore());
    await waitFor(() => expect(result.current.rows).toEqual(['first', 'second']));
    expect(read.mock.calls.map(([before]) => before)).toEqual([null, 'a2', null, 'b2']);
  });

  it('shows the number of the hub only with the list and the read it belongs to', async () => {
    type Answer = (page: ListPage<string>) => void;
    const open: Record<string, Answer[]> = { a: [], b: [] };
    const reads = Object.fromEntries(
      Object.entries(open).map(([list, waiting]) => [
        list,
        () => new Promise<ListPage<string>>((resolve) => waiting.push(resolve)),
      ]),
    );
    const page = (row: string, total?: number): ListPage<string> => ({
      rows: [row],
      nextBefore: 'more',
      truncated: false,
      total,
    });
    const answer = (list: string, index: number, found: ListPage<string>) =>
      act(async () => open[list]![index]!(found));
    const { result, rerender } = renderHook(({ list, version }) => usePagedList(reads[list]!, id, version), {
      initialProps: { list: 'a', version: 0 },
    });
    expect(result.current.total).toBeNull();
    await answer('a', 0, page('a1', 14));
    expect(result.current).toMatchObject({ rows: ['a1'], total: 14 });
    // the list is read again twice: the older answer arrives last and changes nothing
    rerender({ list: 'a', version: 1 });
    rerender({ list: 'a', version: 2 });
    await answer('a', 2, page('a3', 16));
    await answer('a', 1, page('a2', 15));
    expect(result.current).toMatchObject({ rows: ['a3'], total: 16 });
    // a further page names the number anew
    act(() => result.current.paging.loadMore());
    await answer('a', 3, page('a4', 17));
    expect(result.current).toMatchObject({ rows: ['a3', 'a4'], total: 17 });
    // another list starts without a number, also while a further page of the list before is on its way
    act(() => result.current.paging.loadMore());
    rerender({ list: 'b', version: 2 });
    expect(result.current).toMatchObject({ rows: null, total: null });
    await answer('a', 4, page('a5', 18));
    expect(result.current).toMatchObject({ rows: null, total: null });
    // a hub that names no number
    await answer('b', 0, page('b1'));
    expect(result.current).toMatchObject({ rows: ['b1'], total: null });
    act(() => result.current.paging.loadMore());
    await answer('b', 1, page('b2'));
    expect(result.current).toMatchObject({ rows: ['b1', 'b2'], total: null });
  });

  /** A list whose every read waits for the test: `answer` ends the read `index` with a page or a failure. */
  function held() {
    const open: { before: string | null; end: (found: ListPage<string> | HubError) => void }[] = [];
    const read = (before: string | null) =>
      new Promise<ListPage<string>>((resolve, reject) => {
        open.push({ before, end: (found) => (found instanceof HubError ? reject(found) : resolve(found)) });
      });
    const { result, rerender } = renderHook(({ version }) => usePagedList(read, id, version), {
      initialProps: { version: 0 },
    });
    return {
      result,
      reread: (version: number) => rerender({ version }),
      answer: (index: number, found: ListPage<string> | HubError) => act(async () => open[index]!.end(found)),
      asked: () => open.map(({ before }) => before),
      more: () => act(() => result.current.paging.loadMore()),
    };
  }
  const page = (row: string, nextBefore: string | null): ListPage<string> => ({
    rows: [row],
    nextBefore,
    truncated: false,
  });

  it.each([
    ['answered', page('old', null)],
    ['failed', new HubError('unavailable', 503)],
  ])('asks again for a further page that %s after a newer read of the list overtook it', async (_end, late) => {
    const t = held();
    await t.answer(0, page('first', 'a'));
    t.more();
    t.reread(1);
    // the re-read answers first and brings a cursor of its own: the page is asked with that one
    await t.answer(2, page('newest', 'b'));
    expect(t.asked()).toEqual([null, 'a', null, 'b']);
    expect(t.result.current.paging).toMatchObject({ hasMore: true, loading: true });
    await t.answer(1, late);
    expect(t.result.current).toMatchObject({ rows: ['newest'], code: null });
    expect(t.result.current.paging).toMatchObject({ failed: false, loading: true });
    await t.answer(3, page('second', null));
    expect(t.result.current.rows).toEqual(['newest', 'second']);
    expect(t.result.current.paging).toMatchObject({ hasMore: false, failed: false, loading: false });
  });

  it('keeps a further page wanted whose answer comes before that of a newer read', async () => {
    const t = held();
    await t.answer(0, page('first', 'a'));
    t.more();
    t.reread(1);
    await t.answer(1, page('old', null));
    expect(t.result.current.rows).toEqual(['first']);
    await t.answer(2, page('newest', 'b'));
    await t.answer(3, page('second', 'c'));
    expect(t.asked()).toEqual([null, 'a', null, 'b']);
    expect(t.result.current.rows).toEqual(['newest', 'second']);
    // the next read covers both pages
    t.reread(2);
    await t.answer(4, page('newer', 'd'));
    await t.answer(5, page('third', 'e'));
    expect(t.asked().slice(4)).toEqual([null, 'd']);
    expect(t.result.current.rows).toEqual(['newer', 'third']);
  });

  it('reads a page wanted during a read only after it, once and with its cursor', async () => {
    const t = held();
    // nothing follows yet: there is no page to ask for
    t.more();
    await t.answer(0, page('first', 'a'));
    expect(t.asked()).toEqual([null]);
    t.reread(1);
    t.more();
    t.more();
    expect(t.asked()).toEqual([null, null]);
    expect(t.result.current.paging.loading).toBe(true);
    await t.answer(1, page('newest', 'b'));
    expect(t.asked()).toEqual([null, null, 'b']);
    await t.answer(2, page('second', null));
    expect(t.result.current).toMatchObject({ rows: ['newest', 'second'], code: null });
  });

  it('gives a wanted page up when the read before it fails or nothing follows any more', async () => {
    const t = held();
    await t.answer(0, page('first', 'a'));
    t.reread(1);
    t.more();
    await t.answer(1, new HubError('unavailable', 503));
    expect(t.result.current).toMatchObject({ rows: ['first'], code: 'unavailable' });
    expect(t.result.current.paging).toMatchObject({ hasMore: true, failed: false, loading: false });
    t.reread(2);
    t.more();
    await t.answer(2, page('only', null));
    expect(t.result.current).toMatchObject({ rows: ['only'], code: null });
    expect(t.result.current.paging).toMatchObject({ hasMore: false, loading: false });
    expect(t.asked()).toEqual([null, null, null]);
  });

  it.each([
    ['first', 'answered'],
    ['first', 'failed'],
    ['further', 'answered'],
    ['further', 'failed'],
  ])('sets no state by a %s page that %s after the page was left', async (page, end) => {
    // The late answer comes once the test environment has no window, as in passkeys.test.tsx: a state update then reads
    // `window.event` in React and fails outside of the test, so a missing guard is seen; the last render never shows it.
    const waiting: (() => void)[] = [];
    const read = (before: string | null): Promise<ListPage<string>> =>
      before === null && page === 'further'
        ? Promise.resolve({ rows: ['first'], nextBefore: 'second', truncated: false })
        : new Promise((resolve, reject) => {
            waiting.push(() =>
              end === 'answered'
                ? resolve({ rows: ['late'], nextBefore: null, truncated: false })
                : reject(new HubError('unavailable', 503)),
            );
          });
    const { result, unmount } = renderHook(() => usePagedList(read, id, 0));
    if (page === 'further') {
      await waitFor(() => expect(result.current.rows).toEqual(['first']));
      act(() => result.current.paging.loadMore());
      expect(result.current.paging.loading).toBe(true);
    }
    expect(waiting).toHaveLength(1);
    unmount();
    const tick = globalThis.setTimeout;
    const thrown: unknown[] = [];
    const record = (reason: unknown) => thrown.push(reason);
    process.on('unhandledRejection', record);
    vi.stubGlobal('window', undefined);
    try {
      waiting[0]!();
      // every step after the answer, then one more turn in which a rejection nobody handles is reported
      await new Promise((resolve) => tick(resolve, 0));
      await new Promise((resolve) => tick(resolve, 0));
    } finally {
      vi.unstubAllGlobals();
      process.off('unhandledRejection', record);
    }
    expect(thrown).toEqual([]);
  });
});
