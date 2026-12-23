// U-WEB-ui-notifications: the notification center and the bell in jsdom against the core board world: list states
// (error with retry, empty, paging), client-built texts with fallbacks, unread markers, a click that marks read and
// navigates (also when marking fails), "Mark all read" and its failure, the badge from the profile and from live rows
// (99+), toasts that close by themselves after 6 s, with their button, or open their target.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AppSession } from '../../src/core/account/session';
import { HubError } from '../../src/core/net/signedFetch';
import type { PlatformConfig } from '../../src/core/config/check';
import { DIRECT_KIND, SKILLS_KIND } from '../../src/core/notifications/text';
import { setConfig } from '../../src/core/store/slices/config';
import { setProfile } from '../../src/core/store/slices/me';
import { type NotificationRow, receive } from '../../src/core/store/slices/notifications';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { MAX_ROWS, NotificationsScreen, PAGE, WINDOW } from '../../src/ui/screens/notifications/NotificationsScreen';
import { Bell, TOAST_MS } from '../../src/ui/shell/bell/Bell';
import { headerItem } from '../../src/ui/shell/header/bell';
import { boardWorld } from '../core/whiteboards/world';
import { notification } from '../core/notifications/rows';
import { mount } from './chat-world';
import basic from '../../../contracts/fixtures/api/config.response/valid/basic.json';

afterEach(() => vi.useRealTimers());

const ROUTES = [{ path: '/notifications', element: <NotificationsScreen /> }];
const empty = { events: [], next_after: null, head: 0 };

/** An org-level whiteboard row of `org` with the hub's target of it. */
const orgRow = (org: string, id: string, overrides: Partial<NotificationRow> = {}) =>
  notification(id, { org_id: org, target: { kind: 'board', level: 'org', org }, ...overrides });
/** A live frame of such a row with the hub's unread count. */
const frame = (org: string, id: string, unread: number) => ({ ...orgRow(org, id), unread });

async function world() {
  const w = await boardWorld();
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => empty);
  w.client.on(`GET /v1/scopes/${w.wg}/events`, () => empty);
  w.client.on('POST /v1/notifications/read', () => ({ unread: 0 }));
  return w;
}

describe('notification center', () => {
  it('retries a failed load, then shows the empty list', async () => {
    const w = await world();
    w.client.on('GET /v1/notifications', () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, ROUTES, '/notifications');
    const failure = await screen.findByTestId('notifications.error');
    w.client.on('GET /v1/notifications', () => ({ notifications: [], next_before: null }));
    fireEvent.click(within(failure).getByRole('button'));
    expect(await screen.findByTestId('notifications.empty')).toHaveTextContent('No notifications.');
    expect(screen.queryByTestId('notifications.mark-all')).toBeNull();
  });

  it('shows texts, marks read on click and navigates; pages; marks all', async () => {
    const w = await world();
    const task = '0190f000-0000-7000-8000-00000000000c';
    const rows = [
      notification('n3', {
        org_id: w.org,
        kind: 'task.idle',
        wg_id: w.wg,
        task_id: task,
        detail: {},
        target: { kind: 'task', org: w.org, task },
      }),
      orgRow(w.org, 'n2', { read_at: '2026-11-21T12:00:09.000Z' }),
      orgRow(w.org, 'n1', { created_at: '2026-11-21T12:00:01Z' }),
    ];
    const rotation = orgRow(w.org, 'n0', { kind: 'rotation.required', target: { kind: 'members', org: w.org } });
    w.client.on('GET /v1/notifications', (_body, target) =>
      target.includes('before=')
        ? { notifications: [rotation], next_before: null }
        : { notifications: rows, next_before: 'more' },
    );
    const { router } = mount(w, ROUTES, '/notifications');
    const items = () => screen.getAllByTestId('notifications.item');
    await waitFor(() => expect(items()).toHaveLength(3));
    expect(items().map((item) => item.dataset.unread)).toEqual(['true', 'false', 'true']);
    expect(within(items()[0]!).getByTestId('notifications.text')).toHaveTextContent('Task “…” is waiting for you');
    expect(within(items()[1]!).getByTestId('notifications.text')).toHaveTextContent(
      'New whiteboard entry in organization “…”',
    );
    expect(within(items()[2]!).queryByTestId('notifications.item.time')).toBeNull();
    expect(within(items()[0]!).getByTestId('notifications.item.time')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('notifications.more'));
    await waitFor(() => expect(items()).toHaveLength(4));
    expect(screen.queryByTestId('notifications.more')).toBeNull();
    // mark all: a failure, then success
    w.client.on('POST /v1/notifications/read', () => {
      throw new HubError('rate_limited', 429);
    });
    fireEvent.click(screen.getByTestId('notifications.mark-all'));
    expect(await screen.findByTestId('notifications.mark-all.error')).toBeInTheDocument();
    w.client.on('POST /v1/notifications/read', () => ({ unread: 0 }));
    fireEvent.click(screen.getByTestId('notifications.mark-all'));
    await waitFor(() => expect(screen.queryByTestId('notifications.mark-all')).toBeNull());
    // a read row navigates without marking
    const calls = w.client.of('POST /v1/notifications/read').length;
    fireEvent.click(items()[0]!);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/t\//));
    expect(w.client.of('POST /v1/notifications/read')).toHaveLength(calls);
  });

  it('windows many rows newest first and pages with the cursor (ADR-086 section 1)', async () => {
    const w = await world();
    const page = (newest: number, count: number) =>
      Array.from({ length: count }, (_, i) => {
        const n = newest - i;
        return orgRow(w.org, `n${String(n).padStart(4, '0')}`, {
          created_at: new Date(Date.UTC(2026, 10, 21, 12) + n * 1000).toISOString(),
        });
      });
    w.client.on('GET /v1/notifications', (_body, target) =>
      target.includes('before=')
        ? { notifications: page(100, 100), next_before: null }
        : { notifications: page(250, 150), next_before: 'more' },
    );
    mount(w, ROUTES, '/notifications');
    const items = () => screen.getAllByTestId('notifications.item');
    await waitFor(() => expect(items()).toHaveLength(WINDOW));
    const list = screen.getByTestId('notifications.list');
    expect(list.closest('[data-list]')).toHaveAttribute('data-list', 'notifications');
    // newest first, and only the window is rendered
    expect(within(list).getAllByRole('listitem')).toHaveLength(WINDOW);
    expect(items()[0]!.closest('li')).toHaveAttribute('data-key', 'n0250');
    expect(screen.queryByTestId('notifications.more')).toBeNull();
    fireEvent.click(screen.getByTestId('notifications.list.older'));
    expect(items()).toHaveLength(150);
    fireEvent.click(screen.getByTestId('notifications.more'));
    await waitFor(() => expect(items()).toHaveLength(150 + PAGE));
    fireEvent.click(screen.getByTestId('notifications.list.older'));
    expect(items()).toHaveLength(MAX_ROWS);
    expect(items()[0]!.closest('li')).toHaveAttribute('data-key', 'n0200');
    expect(screen.queryByTestId('notifications.more')).toBeNull();
  });

  it('opens a support row in the organization for its members, in the support area for everybody else', async () => {
    const w = await world();
    const TASK_ID = '0190f000-0000-7000-8000-0000000000a7';
    const support = (id: string) =>
      orgRow(w.org, id, { kind: 'support.access', target: { kind: 'task', org: w.org, task: TASK_ID } });
    w.client.on('GET /v1/notifications', () => ({ notifications: [support('n1')], next_before: null }));
    // a member of the organization: the task itself
    w.store.update('me', (me) => ({
      ...me,
      profile: { ...me.profile, orgs: [{ org_id: w.org, role: 'member', private: false, default_wg: w.wg }] },
    }));
    const { router } = mount(w, ROUTES, '/notifications');
    fireEvent.click(await screen.findByTestId('notifications.item'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${w.org}/t/${TASK_ID}`));
    cleanup();
    // a support person outside it: the support area, never a page of an organization it does not belong to
    w.store.update('me', (me) => ({ ...me, profile: { ...me.profile, orgs: [] } }));
    const other = mount(w, ROUTES, '/notifications');
    fireEvent.click(await screen.findByTestId('notifications.item'));
    await waitFor(() => expect(other.router.state.location.pathname).toBe('/support'));
  });

  it('opens a direct message in its conversation only while the hub has the feature on (ADR-1050)', async () => {
    const w = await world();
    const from = '0190f000-0000-7000-8000-0000000000b1';
    const direct = (id: string) =>
      orgRow(w.org, id, {
        kind: DIRECT_KIND,
        detail: { from, message: '0190f000-0000-7000-8000-0000000000b2' },
        target: { kind: 'messages', org: w.org, with: from },
      });
    w.client.on('GET /v1/notifications', () => ({ notifications: [direct('n2'), direct('n1')], next_before: null }));
    // the feature is off: the row is shown and a click marks it read, but there is no route to lead to
    setConfig(w.store, { ...basic, features: { direct_messages: false } } as PlatformConfig);
    const { router } = mount(w, ROUTES, '/notifications');
    const items = await screen.findAllByTestId('notifications.item');
    expect(items).toHaveLength(2);
    fireEvent.click(items[0]!);
    await waitFor(() => expect(w.store.getState().notifications.rows.n2!.read_at).not.toBeNull());
    expect(router.state.location.pathname).toBe('/notifications');
    // the feature is on: the conversation with the sender
    act(() => setConfig(w.store, { ...basic, features: { direct_messages: true } } as PlatformConfig));
    fireEvent.click(screen.getAllByTestId('notifications.item')[1]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${w.org}/messages/${from}`));
  });

  it('navigates even when marking read fails', async () => {
    const w = await world();
    w.client.on('GET /v1/notifications', () => ({
      notifications: [orgRow(w.org, 'n1', { kind: 'invite.accepted', target: { kind: 'members', org: w.org } })],
      next_before: null,
    }));
    w.client.on('POST /v1/notifications/read', () => {
      throw new HubError('unavailable', 503);
    });
    const { router } = mount(w, ROUTES, '/notifications');
    fireEvent.click(await screen.findByTestId('notifications.item'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${w.org}/members`));
    expect(w.store.getState().notifications.rows.n1!.read_at).toBeNull();
  });

  it('opens a failed skill source in the settings of its own organization (ADR-433, review 2 of #433)', async () => {
    const w = await world();
    const other = '0190f000-0000-7000-8000-0000000000ff';
    setProfile(w.store, { orgs: [{ org_id: w.org, default_wg: w.wg, private: false }] });
    setActiveOrg(w.store, other);
    const read = '2026-11-21T12:00:09.000Z';
    w.client.on('GET /v1/notifications', () => ({
      notifications: [
        notification('n1', {
          org_id: w.org,
          kind: SKILLS_KIND,
          read_at: read,
          ref: 'skills::source_not_found',
          detail: { setting: null, error: 'source_not_found' },
          // the hub's target: the page "Organization skills" of the row's organization (agent_hub.notifications.view)
          target: { kind: 'org_skills', org: w.org },
        }),
      ],
      next_before: null,
    }));
    const activate = vi.fn((org: string) => setActiveOrg(w.store, org));
    const rememberOrg = vi.fn<AppSession['rememberOrg']>();
    const routes = [...ROUTES, { path: '/o/:org/skills', element: <p data-testid="skills">skills</p> }];
    const skills = `/o/${w.org}/skills`;
    const { router } = mount(w, routes, '/notifications', 'en', undefined, undefined, { activate, rememberOrg });
    // another organization is active: the click makes the row's organization the active one first
    fireEvent.click(await screen.findByTestId('notifications.item'));
    await waitFor(() => expect(router.state.location.pathname).toBe(skills));
    expect(activate).toHaveBeenCalledWith(w.org);
    expect(rememberOrg).toHaveBeenCalledWith(w.org);
    expect(w.store.getState().session.activeOrg).toBe(w.org);
    // its own organization is active already: nothing is switched
    activate.mockClear();
    rememberOrg.mockClear();
    await act(() => router.navigate('/notifications'));
    fireEvent.click(await screen.findByTestId('notifications.item'));
    await waitFor(() => expect(router.state.location.pathname).toBe(skills));
    expect(activate).not.toHaveBeenCalled();
    expect(rememberOrg).not.toHaveBeenCalled();
  });
});

describe('bell', () => {
  it('shows the badge from the profile and live rows, capped at 99+', async () => {
    const w = await world();
    expect(headerItem).toMatchObject({ id: 'bell', order: 20 });
    setProfile(w.store, { unread_notifications: 0 });
    const { router } = mount(w, [{ path: '/', element: <Bell /> }], '/');
    expect(screen.queryByTestId('bell.badge')).toBeNull();
    expect(screen.getByTestId('bell.link')).toHaveAttribute('aria-label', 'Notifications');
    act(() => setProfile(w.store, { unread_notifications: 120 }));
    expect(screen.getByTestId('bell.badge')).toHaveTextContent('99+');
    act(() => setProfile(w.store, { unread_notifications: 2 }));
    // the frame's count is the hub's (rule E-58)
    act(() => receive(w.store, frame(w.org, 'n1', 3)));
    expect(screen.getByTestId('bell.badge')).toHaveTextContent('3');
    expect(screen.getByTestId('bell.link')).toHaveAttribute('aria-label', 'Notifications, 3 unread');
    fireEvent.click(screen.getByTestId('bell.link'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/notifications'));
  });

  it('keeps the app badge at the unread count, cleared at none', async () => {
    const setAppBadge = vi.fn(async (_count: number) => undefined);
    const clearAppBadge = vi.fn(async () => undefined);
    Object.assign(navigator, { setAppBadge, clearAppBadge });
    try {
      const w = await world();
      setProfile(w.store, { unread_notifications: 2 });
      mount(w, [{ path: '/', element: <Bell /> }], '/');
      expect(setAppBadge).toHaveBeenLastCalledWith(2);
      act(() => receive(w.store, frame(w.org, 'n1', 3)));
      expect(setAppBadge).toHaveBeenLastCalledWith(3);
      act(() => setProfile(w.store, { unread_notifications: 0 }));
      expect(clearAppBadge).toHaveBeenCalledOnce();
    } finally {
      Reflect.deleteProperty(navigator, 'setAppBadge');
      Reflect.deleteProperty(navigator, 'clearAppBadge');
    }
  });

  it('closes toasts by itself, with the button, or by opening the target', async () => {
    const w = await world();
    const { router } = mount(w, [{ path: '/', element: <Bell /> }], '/');
    vi.useFakeTimers();
    act(() => receive(w.store, frame(w.org, 'n1', 1)));
    expect(screen.getByTestId('bell.toasts')).toHaveClass('w-full', 'empty:hidden', 'flex-col', 'gap-2');
    expect(screen.getByTestId('bell.toast.open')).toHaveTextContent('New whiteboard entry in organization “…”');
    // hovering or focusing pauses the timer
    fireEvent.mouseEnter(screen.getByTestId('bell.toast'));
    expect(screen.getByTestId('bell.toast')).toHaveAttribute('data-paused', 'true');
    act(() => vi.advanceTimersByTime(TOAST_MS * 2));
    expect(screen.getByTestId('bell.toast')).toBeInTheDocument();
    fireEvent.mouseLeave(screen.getByTestId('bell.toast'));
    fireEvent.focus(screen.getByTestId('bell.toast.close'));
    act(() => vi.advanceTimersByTime(TOAST_MS * 2));
    expect(screen.getByTestId('bell.toast')).toBeInTheDocument();
    fireEvent.blur(screen.getByTestId('bell.toast.close'));
    act(() => vi.advanceTimersByTime(TOAST_MS - 1));
    expect(screen.getByTestId('bell.toast')).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.queryByTestId('bell.toast')).toBeNull();
    act(() => receive(w.store, frame(w.org, 'n2', 2)));
    fireEvent.click(screen.getByTestId('bell.toast.close'));
    expect(screen.queryByTestId('bell.toast')).toBeNull();
    vi.useRealTimers();
    const target = { kind: 'board', level: 'workgroup', org: w.org, wg: w.wg };
    act(() => receive(w.store, { ...frame(w.org, 'n3', 3), wg_id: w.wg, target }));
    fireEvent.click(screen.getByTestId('bell.toast.open'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${w.org}/w/${w.wg}/whiteboard`));
    await waitFor(() => expect(w.store.getState().notifications.rows.n3!.read_at).not.toBeNull());
  });
});
