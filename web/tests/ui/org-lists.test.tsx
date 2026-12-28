// U-WEB-ui-org-lists (ADR-086 section 1, 06-web.md sections 7.1–7.4): the organization lists at volume – members,
// workgroups, devices, the open org and device invitations and the platform invitations render only their window
// (two pages at first, at most `MAX_ROWS`; the heavy member rows two pages, `MEMBER_MAX_ROWS`, and the heavy device
// cards one page, `DEVICE_MAX_ROWS`), the chips of a row are bounded with "N more – show", server paging shows
// "Load more", and the rows' memo compares content (`sameValue`).
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { formatTime } from '../../src/core/encoding/time';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import type { DeviceRow } from '../../src/core/org/devices';
import { type Directory, EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import type { InviteRow } from '../../src/core/org/invites';
import type { ListPage } from '../../src/core/org/pages';
import type { MemberRow } from '../../src/core/org/members';
import type { WorkgroupRow } from '../../src/core/org/workgroups';
import type { PlatformInviteRow } from '../../src/core/platform/invites';
import { DEVICE_MAX_ROWS, DeviceList, deviceListRows } from '../../src/ui/screens/devices/DevicesScreen';
import { MAX_ROWS, PAGE, sameValue } from '../../src/ui/screens/members/lists';
import { MEMBER_MAX_ROWS, MemberList } from '../../src/ui/screens/members/MembersScreen';
import { InviteList } from '../../src/ui/screens/members/OpenInvites';
import { usePagedList } from '../../src/ui/screens/members/usePagedList';
import { PlatformInviteRows } from '../../src/ui/screens/platform-invites/PlatformInvitesScreen';
import { WorkgroupList } from '../../src/ui/screens/workgroups/WorkgroupsScreen';
import { I18nProvider } from '../../src/ui/i18n';
import { toEnd } from './reach';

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

/** Rendered rows and the list's own counts. */
function shown(testId: string) {
  const list = screen.getByTestId(testId);
  return { rows: list.querySelectorAll(':scope > li').length, total: list.dataset.total, shown: list.dataset.shown };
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

  it('renders at most the window of 600 members in the card table', () => {
    const onOpen = vi.fn();
    show(<MemberList rows={ids('u').map(member)} admin directory={directory} onOpen={onOpen} />);
    const items = () => screen.getAllByTestId('members.item');
    // heavy rows: the members' window is two pages (`MEMBER_MAX_ROWS`, below the table's `MAX_ROWS`), within the page
    // budget of elements (KOR-35)
    expect(MEMBER_MAX_ROWS).toBe(2 * PAGE);
    expect(MEMBER_MAX_ROWS).toBeLessThan(MAX_ROWS);
    expect(items()).toHaveLength(MEMBER_MAX_ROWS);
    expect(screen.getByTestId('members.list').querySelectorAll('*').length).toBeLessThan(ELEMENT_BUDGET);
    expect(screen.getByTestId('members.list.below')).toHaveTextContent(
      `${COUNT - MEMBER_MAX_ROWS} more members – show`,
    );
    expect(screen.queryByTestId('members.list.above')).toBeNull();
    for (let i = 0; i < 20 && screen.queryByTestId('members.list.below') !== null; i += 1)
      fireEvent.click(screen.getByTestId('members.list.below'));
    expect(items()).toHaveLength(MEMBER_MAX_ROWS);
    expect(items().at(-1)).toHaveAttribute('data-member', `u${String(COUNT - 1).padStart(4, '0')}`);
    expect(screen.getByTestId('members.list.above')).toHaveTextContent(
      `${COUNT - MEMBER_MAX_ROWS} members above – show`,
    );
    for (let i = 0; i < 20 && screen.queryByTestId('members.list.above') !== null; i += 1)
      fireEvent.click(screen.getByTestId('members.list.above'));
    const first = items()[0]!;
    expect(first).toHaveAttribute('data-member', 'u0000');
    // the sort arrow of the name orders the rows; a second click turns the order round
    const sort = screen.getAllByTestId('members.list.sort').find((button) => button.dataset.column === 'name')!;
    fireEvent.click(sort);
    fireEvent.click(sort);
    expect(items()[0]).toHaveAttribute('data-member', `u${String(COUNT - 1).padStart(4, '0')}`);
    fireEvent.click(sort);
    // 20 workgroups: one quiet line; every explicit access but the default one can be removed from the row menu
    expect(within(first).getByTestId('members.item.access')).toHaveTextContent('Group 19 Read');
    fireEvent.click(within(items()[0]!).getByTestId('members.item.menu.more'));
    expect(within(items()[0]!).getAllByTestId('members.item.ungrant')).toHaveLength(wgs.length - 1);
    fireEvent.click(within(items()[0]!).getAllByTestId('members.item.ungrant').at(-1)!);
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ kind: 'ungrant', wg: wgs.at(-1) }));
  });

  it("shows the hub's waiting tasks per member as it counts them, nothing added up", () => {
    const rows = ids('u', 2).map(member);
    const states = (waiting: number, merge: number) => ({ merge, waiting, working: 0, noagent: 0, done: 0 });
    const people = {
      order: ['u0001'],
      counts: new Map([['u0001', { open: 5, active: 1, byWorkState: states(2, 1) }]]),
      complete: true,
      workStates: true as const,
    };
    show(<MemberList rows={rows} admin={false} directory={directory} onOpen={vi.fn()} people={people} />);
    // `by_work_state.waiting` alone (the merge state is not added); open and running are the hub's `open` and `active`
    expect(screen.getAllByTestId('members.item.waiting').map((cell) => cell.textContent)).toEqual([
      '0 waiting',
      '2 waiting',
    ]);
    expect(screen.getAllByTestId('members.item.open').map((cell) => cell.textContent)).toEqual(['0 open', '5 open']);
    expect(screen.getAllByTestId('members.item.running').map((cell) => cell.textContent)).toEqual([
      '0 running',
      '1 running',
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
    show(<MemberList rows={rows} admin={false} directory={directory} onOpen={vi.fn()} people={people} />);
    const open = () => screen.getAllByTestId('members.item.open').map((cell) => cell.textContent);
    expect(open()).toEqual(['0 open', '4 open', '7 open']);
    expect(screen.getAllByTestId('members.item.running').map((cell) => cell.textContent)).toEqual([
      '0 running',
      '1 running',
      '3 running',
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
    expect(screen.getAllByTestId('workgroups.item')).toHaveLength(MAX_ROWS);
    for (let i = 0; i < 20 && screen.queryByTestId('workgroups.list.below') !== null; i += 1)
      fireEvent.click(screen.getByTestId('workgroups.list.below'));
    expect(screen.getAllByTestId('workgroups.item')).toHaveLength(MAX_ROWS);
    expect(screen.getByTestId('workgroups.list.above')).toHaveTextContent(
      `${COUNT - MAX_ROWS} workgroups above – show`,
    );
    // only rendered rows read their default device (never one read per workgroup of the org)
    expect(placementReads.count).toBeGreaterThan(0);
    expect(new Set(screen.getAllByTestId('workgroups.item').map((row) => row.dataset.wg)).size).toBe(MAX_ROWS);
  });

  it('renders at most the window of 600 devices, with bounded workgroup chips', () => {
    const rows = ids('d').map((id): DeviceRow => ({
      id,
      label: null,
      kind: 'org',
      platformSeq: null,
      decertified: false,
      workgroups: wgs,
      explicit: wgs,
      org: false,
      selfJoined: false,
      hub: null,
    }));
    const context = { admin: false, toOrg: false, names, onOpen: () => undefined };
    show(<DeviceList items={deviceListRows(rows, context, null)} actions={{ org: 'o', flip: () => undefined }} />);
    // its cards are heavy rows: a window of one page (`DEVICE_MAX_ROWS`, ADR-086 section 1), not the table's
    expect(shown('devices.list').rows).toBe(DEVICE_MAX_ROWS);
    expect(screen.getByTestId('devices.list.older')).toBeInTheDocument();
    toEnd('devices.list');
    expect(shown('devices.list').rows).toBe(DEVICE_MAX_ROWS);
    const first = screen.getAllByTestId('devices.item')[0]!;
    // the workgroups are one quiet line
    expect(within(first).getByTestId('devices.item.wgs')).toHaveTextContent('Group 0, Group 1');
    expect(within(first).getByTestId('devices.item.wgs')).toHaveTextContent('Group 19');
  });

  it('windows 600 open invitations and asks the loader for the next page', () => {
    const rows = ids('i').map((id): InviteRow => ({
      invite_id: id,
      kind: 'device',
      state: 'open',
      status: 'open',
      accepted_by: null,
      created_at: formatTime(Date.now()),
      expires_at: formatTime(Date.now() + 3_600_000),
      created_by: 'u',
    }));
    const loadMore = vi.fn();
    const onRevoke = vi.fn();
    const paging = { hasMore: true, loading: false, failed: false, loadMore };
    const view = show(
      <InviteList prefix="devices.invites" rows={rows} busy={false} onRevoke={onRevoke} paging={paging} />,
    );
    const invites = () => screen.getAllByTestId('devices.invites.item');
    expect(invites()).toHaveLength(MAX_ROWS);
    for (let i = 0; i < 20 && screen.queryByTestId('devices.invites.rows.below') !== null; i += 1)
      fireEvent.click(screen.getByTestId('devices.invites.rows.below'));
    expect(invites()).toHaveLength(MAX_ROWS);
    // the window reached the loaded end (the oldest rows dropped at the other end): "Load more" for the next page
    expect(screen.getByTestId('devices.invites.rows.above')).toBeInTheDocument();
    expect(screen.getByTestId('devices.invites.rows.load-more')).toBeInTheDocument();
    view.unmount();
    show(
      <InviteList prefix="members.invites" rows={rows.slice(0, 3)} busy={false} onRevoke={onRevoke} paging={paging} />,
    );
    fireEvent.click(screen.getByTestId('members.invites.rows.load-more'));
    expect(loadMore).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getAllByTestId('members.invites.menu.more')[0]!);
    fireEvent.click(screen.getByTestId('members.invites.revoke'));
    expect(onRevoke).toHaveBeenCalledWith('i0000');
  });

  it('windows 600 platform invitations and pages them', () => {
    const rows = ids('p').map((id): PlatformInviteRow => ({
      invite_id: id,
      kind: 'user',
      state: 'expired',
      created_by: null,
      created_at: formatTime(Date.now()),
      expires_at: formatTime(Date.now()),
      registered: false,
      used_at: null,
      revoked_at: null,
    }));
    const loadMore = vi.fn();
    const view = show(<PlatformInviteRows rows={rows} busy={false} onRevoke={() => undefined} />);
    const invites = () => screen.getAllByTestId('platform-invites.item');
    expect(invites()).toHaveLength(MAX_ROWS);
    // the card table marks its window as the shared list `platform-invites` (the volume checks read it)
    const table = screen.getByTestId('platform-invites.table');
    expect(table).toHaveAttribute('data-list', 'platform-invites');
    expect(table.querySelector('[data-shown]')).toHaveAttribute('data-shown', String(MAX_ROWS));
    for (let i = 0; i < 20 && screen.queryByTestId('platform-invites.rows.below') !== null; i += 1)
      fireEvent.click(screen.getByTestId('platform-invites.rows.below'));
    expect(invites()).toHaveLength(MAX_ROWS);
    expect(invites().at(-1)).toHaveAttribute('data-invite', rows.at(-1)!.invite_id);
    view.unmount();
    show(
      <PlatformInviteRows
        rows={rows.slice(0, 2)}
        busy={false}
        onRevoke={() => undefined}
        paging={{ hasMore: true, loading: true, failed: false, loadMore }}
      />,
    );
    expect(screen.getByTestId('platform-invites.rows.load-more')).toBeDisabled();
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
});
