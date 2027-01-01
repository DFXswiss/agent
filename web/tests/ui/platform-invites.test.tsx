// U-WEB-ui-platform-invites (screen): the route only for verified inviters (loading, not available), the category
// "Platform" of the main navigation and its sub-navigation only for inviters (ADR-765), creating an invitation shown once (the same ID again after a failure), the list with every state
// and the revocation – in jsdom against the org world of tests/core/org/world.ts.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { formatTime } from '../../src/core/encoding/time';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import type { PlatformInviteRow } from '../../src/core/platform/invites';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { setActiveOrg } from '../../src/core/store/slices/session';
import {
  INVITES_MAX_ROWS,
  PlatformInvitesAllScreen,
} from '../../src/ui/screens/platform-invites/PlatformInvitesAllScreen';
import { PlatformInvitesScreen } from '../../src/ui/screens/platform-invites/PlatformInvitesScreen';
import { CategoryNav } from '../../src/ui/shell/CategoryNav';
import { Nav } from '../../src/ui/shell/Nav';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { mount } from './org-world';
import { readOn } from './reach';

const at = [
  {
    path: '/platform/invites',
    element: (
      <>
        <Nav />
        <CategoryNav />
        <PlatformInvitesScreen />
      </>
    ),
  },
];

const all = [{ path: '/platform/invites/all', element: <PlatformInvitesAllScreen /> }];

/** Grants (or not) the role `inviter` to the world's user in the browser's verified platform log. */
function inviter(w: OrgWorld, granted: boolean) {
  const current = w.store.getState().orgs.platform!;
  const roles = granted ? new Map([[pairKey(w.me.id, 'inviter'), 1]]) : new Map<string, number>();
  setPlatform(w.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
}

const row = (id: string, extra: Partial<PlatformInviteRow> = {}): PlatformInviteRow => ({
  invite_id: id,
  kind: 'user',
  state: 'open',
  created_by: null,
  created_at: formatTime(Date.now() - 60_000),
  expires_at: formatTime(Date.now() + 3600_000),
  registered: false,
  used_at: null,
  revoked_at: null,
  ...extra,
});

describe('platform invitations', () => {
  it('waits for the platform log and is not available without the inviter role', async () => {
    const none = await orgWorld({ noPlatform: true });
    none.context.refreshLog.mockRejectedValueOnce(new Error('offline'));
    mount(none, at, '/platform/invites');
    expect(screen.getByTestId('platform-invites.loading')).toBeVisible();
    // without an active org nothing can refresh the platform log
    expect(none.context.refreshLog).not.toHaveBeenCalled();
    act(() => setActiveOrg(none.store, none.org));
    await waitFor(() => expect(none.context.refreshLog).toHaveBeenCalledWith(none.org));
    expect(screen.queryByTestId('shell.nav.platform')).toBeNull();
    const w = await orgWorld();
    inviter(w, false);
    mount(w, at, '/platform/invites');
    expect(screen.getByTestId('platform-invites.forbidden')).toBeVisible();
    // no platform role: no category "Platform" and no sub-navigation of it
    expect(screen.queryByTestId('shell.nav.platform')).toBeNull();
    expect(screen.queryByTestId('shell.subnav.platform-invites')).toBeNull();
    expect(screen.queryByTestId('platform-invites.screen')).toBeNull();
  });

  it('creates an invitation shown once, lists every state and revokes open ones', async () => {
    const w = await orgWorld();
    inviter(w, true);
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    const rows: PlatformInviteRow[] = [
      row('used', { state: 'used', used_at: formatTime(Date.now()), registered: true }),
      row('revoked', { state: 'revoked', revoked_at: formatTime(Date.now()) }),
      row('expired', { state: 'expired' }),
      row('registered', { registered: true }),
    ];
    // a fresh array per answer, as JSON over the wire
    w.client.on('GET /v1/platform/invites', () => ({ invites: [...rows] }));
    let fail = true;
    w.client.on('POST /v1/platform/invites', (raw) => {
      if (fail) {
        fail = false;
        throw new HubError('unavailable', 503);
      }
      // the hub sets the expiry from the hours by its own clock
      const body = raw as { invite_id: string; hours: number };
      const expires = formatTime(Date.now() + body.hours * 3600_000);
      rows.unshift(row(body.invite_id, { expires_at: expires }));
      return { expires_at: expires };
    });
    w.client.on('POST /v1/platform/invites/registered/revoke', () => {
      rows[rows.length - 1] = row('registered', { state: 'revoked', revoked_at: formatTime(Date.now()) });
      return {};
    });
    mount(w, at, '/platform/invites');
    // an inviter is a platform admin too: the category "Platform" leads to its first page, the overview of devices and
    // VMs, and is current on the invitations; its sub-navigation holds both pages (ADR-765)
    const platform = screen.getByTestId('shell.nav.platform');
    expect(platform).toHaveAttribute('href', '/platform/fleet');
    expect(platform).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('shell.subnav')).toHaveAttribute('data-category', 'platform');
    expect(screen.getByTestId('shell.subnav.platform-fleet')).toHaveAttribute('href', '/platform/fleet');
    expect(screen.getByTestId('shell.subnav.platform-invites')).toHaveAttribute('href', '/platform/invites');
    expect(screen.getByTestId('shell.subnav.platform-invites')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('shell.subnav.platform-invites')).toHaveTextContent('Invitations');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(4));
    const states = screen.getAllByTestId('platform-invites.item').map((node) => node.dataset.state);
    expect(states).toEqual(['used', 'revoked', 'expired', 'open']);
    const [used, revoked] = screen.getAllByTestId('platform-invites.item');
    expect(used).toHaveTextContent('Used');
    expect(used).not.toHaveTextContent('Passkey registered');
    expect(revoked).toHaveTextContent('Revoked');
    // the state as a ring and its word; only an open invitation has a menu, with "Revoke"
    expect(within(used!).getByTestId('platform-invites.item.state')).toHaveAttribute('data-tone', 'good');
    expect(screen.getAllByTestId('platform-invites.item.menu.more')).toHaveLength(1);
    expect(screen.getAllByTestId('platform-invites.item').at(-1)).toHaveTextContent('Passkey registered');
    // the form card stands on the page (the prototype's), with the default validity
    expect(screen.getByTestId('platform-invites.expiry')).toHaveValue('72');
    fireEvent.change(screen.getByTestId('platform-invites.expiry'), { target: { value: '168' } });
    fireEvent.click(screen.getByTestId('platform-invites.submit'));
    await waitFor(() =>
      expect(screen.getByTestId('platform-invites.error')).toHaveAttribute('data-code', 'unavailable'),
    );
    // the retry must be the identical request: the validity is fixed after the first attempt
    expect(screen.getByTestId('platform-invites.expiry')).toBeDisabled();
    fireEvent.click(screen.getByTestId('platform-invites.submit'));
    const code = (await screen.findByTestId('platform-invites.code')).textContent!;
    const [first, second] = w.client
      .of('POST /v1/platform/invites')
      .map((call) => call.body as Record<string, unknown>);
    expect(second).toEqual(first);
    expect(second).toMatchObject({ hours: 168 });
    expect(second).not.toHaveProperty('expires_at');
    expect(JSON.stringify(w.client.calls)).not.toContain(code);
    expect(screen.getByTestId('platform-invites.link')).toHaveTextContent(`https://hub.example/invite#${code}`);
    expect(screen.getByTestId('platform-invites.warning')).toBeVisible();
    fireEvent.click(screen.getByTestId('platform-invites.copy-link'));
    await waitFor(() => expect(screen.getByTestId('platform-invites.copy-link')).toHaveTextContent('Copied'));
    writeText.mockRejectedValueOnce(new Error('denied'));
    fireEvent.click(screen.getByTestId('platform-invites.copy-code'));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId('platform-invites.copy-code')).toHaveTextContent('Copy code');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(5));
    fireEvent.click(screen.getByTestId('platform-invites.done'));
    expect(screen.queryByTestId('platform-invites.code')).toBeNull();
    // revoke the open invitation of the list ("registered" stays revocable until it is used)
    const registered = screen.getAllByTestId('platform-invites.item').at(-1)!;
    fireEvent.click(within(registered).getByTestId('platform-invites.item.menu.more'));
    fireEvent.click(screen.getByTestId('platform-invites.item.revoke'));
    await waitFor(() =>
      expect(screen.getAllByTestId('platform-invites.item').at(-1)).toHaveAttribute('data-state', 'revoked'),
    );
  });

  it('shows failures of the list and of a revocation, and an empty list', async () => {
    const w = await orgWorld();
    inviter(w, true);
    w.client.on('GET /v1/platform/invites', () => null);
    mount(w, at, '/platform/invites');
    await waitFor(() =>
      expect(screen.getByTestId('platform-invites.list.error')).toHaveAttribute('data-code', 'unavailable'),
    );
    const other = await orgWorld();
    inviter(other, true);
    other.client.on('GET /v1/platform/invites', () => ({ invites: [row('a')] }));
    other.client.on('POST /v1/platform/invites/a/revoke', () => {
      throw new HubError('invite_consumed', 409);
    });
    mount(other, at, '/platform/invites');
    fireEvent.click(await screen.findByTestId('platform-invites.item.menu.more'));
    fireEvent.click(screen.getByTestId('platform-invites.item.revoke'));
    await waitFor(() =>
      expect(screen.getByTestId('platform-invites.list.revoke-error')).toHaveAttribute('data-code', 'invite_consumed'),
    );
    const empty = await orgWorld();
    inviter(empty, true);
    empty.client.on('GET /v1/platform/invites', () => ({ invites: [], next_before: null, total: 0 }));
    mount(empty, at, '/platform/invites');
    await waitFor(() => expect(screen.getByTestId('platform-invites.list.empty')).toBeVisible());
  });

  it('waits on the list page for the platform log, and tells a failed read from an empty list', async () => {
    const waiting = await orgWorld({ noPlatform: true });
    mount(waiting, all, '/platform/invites/all');
    expect(screen.getByTestId('platform-invites.loading')).toBeVisible();
    expect(waiting.client.of('GET /v1/platform/invites')).toHaveLength(0);
    cleanup();
    const failing = await orgWorld();
    inviter(failing, true);
    failing.client.on('GET /v1/platform/invites', () => {
      throw new HubError('unavailable', 503);
    });
    mount(failing, all, '/platform/invites/all');
    expect(await screen.findByTestId('platform-invites.list.error')).toHaveAttribute('data-code', 'unavailable');
    // neither still loading nor empty
    expect(screen.queryByTestId('lists.loading')).toBeNull();
    expect(screen.queryByTestId('platform-invites.list.empty')).toBeNull();
    failing.client.on('GET /v1/platform/invites', () => ({ invites: [row('a')], next_before: null, total: 1 }));
    fireEvent.click(screen.getByTestId('platform-invites.list.error.retry'));
    expect(await screen.findAllByTestId('platform-invites.item')).toHaveLength(1);
    expect(screen.queryByTestId('platform-invites.list.error')).toBeNull();
    cleanup();
    const empty = await orgWorld();
    inviter(empty, true);
    empty.client.on('GET /v1/platform/invites', () => ({ invites: [], next_before: null, total: 0 }));
    mount(empty, all, '/platform/invites/all');
    expect(await screen.findByTestId('platform-invites.list.empty')).toBeVisible();
    expect(screen.queryByTestId('platform-invites.list.error')).toBeNull();
  });

  it('asks for the ten newest and names the total of the hub in its one link', async () => {
    const w = await orgWorld();
    inviter(w, true);
    const newest = Array.from({ length: 10 }, (_, n) => row(`i${n}`));
    w.client.on('GET /v1/platform/invites', () => ({ invites: newest, next_before: 'c1', total: 57 }));
    mount(w, at, '/platform/invites');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(10));
    expect(w.client.of('GET /v1/platform/invites').map((call) => call.target)).toEqual([
      '/v1/platform/invites?limit=10',
    ]);
    const link = screen.getByTestId('platform-invites.newest.show-all');
    expect(link).toHaveAttribute('href', '/platform/invites/all');
    expect(link).toHaveAttribute('data-total', '57');
  });

  it('keeps the list page to verified inviters and reads nothing for anyone else', async () => {
    const w = await orgWorld();
    inviter(w, false);
    mount(w, all, '/platform/invites/all');
    expect(screen.getByTestId('platform-invites.forbidden')).toBeVisible();
    expect(w.client.of('GET /v1/platform/invites')).toHaveLength(0);
  });

  it('reads the hub list page by page, keeps the loaded range on a re-read and shows a cut answer', async () => {
    const w = await orgWorld();
    inviter(w, true);
    let older = 'b';
    // a fresh array per answer, as JSON over the wire
    w.client.on('GET /v1/platform/invites', (_body, target) =>
      String(target).includes('before=')
        ? { invites: [row(older, { state: 'used' })], next_before: null }
        : { invites: [row('a')], next_before: 'c1' },
    );
    w.client.on('POST /v1/platform/invites/a/revoke', () => ({}));
    mount(w, all, '/platform/invites/all');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(1));
    readOn('platform-invites.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(2));
    expect(screen.queryByTestId('platform-invites.all.rows.older')).toBeNull();
    // a revocation reads both loaded pages again
    older = 'c';
    fireEvent.click(screen.getByTestId('platform-invites.item.menu.more'));
    fireEvent.click(screen.getByTestId('platform-invites.item.revoke'));
    await waitFor(() =>
      expect(screen.getAllByTestId('platform-invites.item').map((node) => node.dataset.invite)).toEqual(['a', 'c']),
    );
    expect(w.client.of('GET /v1/platform/invites').map((call) => call.target)).toEqual([
      '/v1/platform/invites?sort=newest&limit=100',
      '/v1/platform/invites?sort=newest&before=c1&limit=100',
      '/v1/platform/invites?sort=newest&limit=100',
      '/v1/platform/invites?sort=newest&before=c1&limit=100',
    ]);
    expect(screen.queryByTestId('platform-invites.list.truncated')).toBeNull();
    // an old hub refuses the parameters: the whole list once more, cut at its cap
    const old = await orgWorld();
    inviter(old, true);
    old.client.on('GET /v1/platform/invites', (_body, target) => {
      if (String(target).includes('?')) throw new HubError('request_invalid', 400);
      return { invites: [row('x')], truncated: true };
    });
    mount(old, at, '/platform/invites');
    await waitFor(() => expect(screen.getByTestId('platform-invites.list.truncated')).toBeVisible());
    expect(screen.getByTestId('platform-invites.list.truncated')).toHaveTextContent('only the newest invitations');
  });

  it('renders at most INVITES_MAX_ROWS invitations, however often the window moves (KOR-35)', async () => {
    const w = await orgWorld();
    inviter(w, true);
    // the heaviest row: an open invitation has the menu, a registered one the note as well
    const many = Array.from({ length: 300 }, (_, n) => row(`i${n}`, { registered: true }));
    w.client.on('GET /v1/platform/invites', () => ({ invites: [...many], next_before: null, total: many.length }));
    mount(w, all, '/platform/invites/all');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(50));
    expect(INVITES_MAX_ROWS).toBe(100);
    // the volume gate moves the window five times, and its end may come into view once more: here the whole list passes
    for (let move = 0; screen.queryByTestId('platform-invites.all.rows.older') !== null; move += 1) {
      expect(move).toBeLessThan(20);
      readOn('platform-invites.all.rows');
      expect(screen.getAllByTestId('platform-invites.item').length).toBeLessThanOrEqual(INVITES_MAX_ROWS);
      // the page budget of KOR-35 is 6 000 elements; the page stays below two thirds of it with every window
      expect(document.getElementsByTagName('*').length).toBeLessThan(4000);
    }
    expect(screen.getAllByTestId('platform-invites.item').at(-1)).toHaveAttribute('data-invite', 'i299');
    expect(screen.getByTestId('platform-invites.all.rows')).toHaveAttribute('data-shown', String(INVITES_MAX_ROWS));
  });

  it('has the hub turn the order round and search by the ID, over the whole list', async () => {
    const w = await orgWorld();
    inviter(w, true);
    const rows = ['c', 'b', 'a'].map((id) => row(id));
    w.client.on('GET /v1/platform/invites', (_body, target) => ({
      invites: String(target).includes('sort=oldest') ? [...rows].reverse() : [...rows],
      next_before: null,
      total: rows.length,
    }));
    w.client.on('POST /v1/platform/invites/search', (body) => ({
      invites: rows.filter((one) => one.invite_id.includes((body as { q: string }).q)),
      next_before: null,
    }));
    const shown = () => screen.queryAllByTestId('platform-invites.item').map((node) => node.dataset.invite);
    const targets = () => w.client.of('GET /v1/platform/invites').map((call) => call.target);
    mount(w, all, '/platform/invites/all');
    await waitFor(() => expect(shown()).toEqual(['c', 'b', 'a']));
    const sort = screen.getByTestId('platform-invites.all.sort');
    fireEvent.change(sort, { target: { value: 'oldest' } });
    // the control stays while the hub is asked, and so does the focus on it
    expect(screen.getByTestId('platform-invites.all.sort')).toBe(sort);
    expect(shown()).toEqual([]);
    await waitFor(() => expect(shown()).toEqual(['a', 'b', 'c']));
    expect(screen.getByTestId('platform-invites.all.sort')).toBe(sort);
    expect(screen.getByTestId('platform-invites.all.count')).toHaveTextContent('3 entries');
    const search = screen.getByRole('searchbox', { name: 'Search by ID' });
    // one read for what was typed, not one per letter
    fireEvent.change(search, { target: { value: 'x' } });
    fireEvent.change(search, { target: { value: ' b ' } });
    await waitFor(() => expect(shown()).toEqual(['b']));
    // the hub names no number of the hits, and the page counts none, though it read them all
    expect(screen.queryByTestId('platform-invites.all.count')).toBeNull();
    expect(targets()).toEqual([
      '/v1/platform/invites?sort=newest&limit=100',
      '/v1/platform/invites?sort=oldest&limit=100',
    ]);
    expect(w.client.of('POST /v1/platform/invites/search').map((call) => call.body)).toEqual([
      { sort: 'oldest', q: 'b', limit: 100 },
    ]);
    // no hit is no empty list
    fireEvent.change(search, { target: { value: 'none' } });
    expect(await screen.findByTestId('platform-invites.all.none')).toBeVisible();
    expect(screen.queryByTestId('platform-invites.list.empty')).toBeNull();
  });

  it('lets a screen reader hear the answer of a search once, and nothing before it or of a failed one', async () => {
    const w = await orgWorld();
    inviter(w, true);
    w.client.on('GET /v1/platform/invites', () => ({ invites: [row('b'), row('a')], next_before: null, total: 2 }));
    const open: { readonly answer: (ids: readonly string[]) => void; readonly fail: () => void }[] = [];
    w.client.on('POST /v1/platform/invites/search', () => {
      return new Promise((resolve, reject) => {
        open.push({
          answer: (ids) => resolve({ invites: ids.map((id) => row(id)), next_before: null }),
          fail: () => reject(new HubError('unavailable', 503)),
        });
      });
    });
    mount(w, all, '/platform/invites/all');
    const search = await screen.findByRole('searchbox');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(2));
    const region = screen.getByTestId('platform-invites.all.changed');
    expect(region).toBeEmptyDOMElement();
    // every node the region ever got: one per announcement
    const heard: (string | null)[] = [];
    const take = (records: readonly MutationRecord[]) =>
      records.forEach((record) => record.addedNodes.forEach((node) => heard.push(node.textContent)));
    const observer = new MutationObserver(take);
    observer.observe(region, { childList: true });
    const said = () => {
      take(observer.takeRecords());
      return heard;
    };
    const type = (...texts: readonly string[]) =>
      texts.forEach((value) => fireEvent.change(search, { target: { value } }));
    // several keystrokes, then the pause and the open request
    type('x', 'xb', 'b');
    expect(said()).toEqual([]);
    await waitFor(() => expect(open).toHaveLength(1));
    expect(said()).toEqual([]);
    await act(async () => open[0]!.answer(['b']));
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(1));
    expect(said()).toEqual(['The list was updated.']);
    // no hit
    type('n', 'none');
    await waitFor(() => expect(open).toHaveLength(2));
    expect(said()).toHaveLength(1);
    await act(async () => open[1]!.answer([]));
    expect(await screen.findByTestId('platform-invites.all.none')).toBeVisible();
    expect(said()).toEqual(['The list was updated.', 'No entry matches this selection.']);
    // a failed request has no result to say
    type('a');
    await waitFor(() => expect(open).toHaveLength(3));
    await act(async () => open[2]!.fail());
    expect(await screen.findByTestId('platform-invites.list.error')).toBeVisible();
    expect(said()).toHaveLength(2);
    observer.disconnect();
  });

  it('opens a saved search with one request, its text in the body', async () => {
    const w = await orgWorld();
    inviter(w, true);
    w.client.on('POST /v1/platform/invites/search', () => ({ invites: [row('b')], next_before: null }));
    mount(w, all, '/platform/invites/all#q=b');
    expect((await screen.findByTestId('platform-invites.item')).dataset.invite).toBe('b');
    expect(w.client.of('POST /v1/platform/invites/search').map((call) => call.body)).toEqual([
      { sort: 'newest', q: 'b', limit: 100 },
    ]);
    expect(w.client.of('GET /v1/platform/invites')).toEqual([]);
    expect(await screen.findByRole('searchbox')).toHaveValue('b');
  });

  it('offers neither an order nor a search on a hub that knows none', async () => {
    const w = await orgWorld();
    inviter(w, true);
    w.client.on('GET /v1/platform/invites', (_body, target) => {
      if (String(target).includes('sort=')) throw new HubError('request_invalid', 400);
      return { invites: [row('b'), row('a')], next_before: null, total: 2 };
    });
    w.client.on('POST /v1/platform/invites/search', () => {
      throw new HubError('not_found', 404);
    });
    mount(w, all, '/platform/invites/all?sort=oldest#q=a');
    await waitFor(() => expect(screen.getAllByTestId('platform-invites.item')).toHaveLength(2));
    expect(screen.queryByTestId('platform-invites.all.sort')).toBeNull();
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(screen.queryByTestId('platform-invites.list.error')).toBeNull();
    // the list as it is, never taken for the hits of the search
    expect(w.client.of('GET /v1/platform/invites').map((call) => call.target)).toEqual([
      '/v1/platform/invites?limit=100',
    ]);
  });
});
