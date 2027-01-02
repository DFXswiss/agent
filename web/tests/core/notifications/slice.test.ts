// The notifications slice: row checks, live frames (new unread rows count and open a toast, known or read rows do
// not), the unread count against the profile's (adjusted count wins while the profile count is unchanged), marking
// read, mark all, toasts, list states and the frame registration.
import { describe, expect, it } from 'vitest';
import { applyFrame, frameHandlers } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';
import { setProfile } from '../../../src/core/store/slices/me';
import {
  dismissToast,
  frames,
  isNotificationRow,
  markAllRead,
  markRead,
  MAX_TOASTS,
  profileUnread,
  putPage,
  receive,
  selectUnread,
  setListError,
  setListLoading,
  sortedRows,
} from '../../../src/core/store/slices/notifications';
import { notification } from './rows';

describe('rows', () => {
  it('checks the row shape', () => {
    expect(isNotificationRow(notification('n1'))).toBe(true);
    // org-less rows exist only for the account-level kind (11-agent-access.md section 8)
    expect(isNotificationRow(notification('n1', { kind: 'agent.account_change', org_id: null }))).toBe(true);
    expect(isNotificationRow(notification('n1', { org_id: null }))).toBe(false);
    // and for the requests to the operator (ADR-079), which concern an org the operator is no member of
    expect(isNotificationRow(notification('n1', { kind: 'operator.request', org_id: null }))).toBe(true);
    expect(isNotificationRow(notification('n1', { kind: 'device.needed', org_id: null }))).toBe(false);
    expect(isNotificationRow(notification('n1', { read_at: '2026-11-21T12:00:00.000Z' }))).toBe(true);
    expect(isNotificationRow({ ...notification('n1'), wg_id: 3 })).toBe(false);
    expect(isNotificationRow({ ...notification('n1'), read_at: 3 })).toBe(false);
    expect(isNotificationRow({ ...notification('n1'), notification_id: '' })).toBe(false);
    expect(isNotificationRow('n1')).toBe(false);
  });

  it('checks the hub detail and target (rule E-58), and refuses the old row without them', () => {
    const { detail: _detail, target: _target, ...old } = notification('n1');
    expect(isNotificationRow(old)).toBe(false);
    expect(isNotificationRow(notification('n1', { detail: null }))).toBe(true);
    expect(isNotificationRow({ ...notification('n1'), detail: 'entry' })).toBe(false);
    const target = (value: unknown) => isNotificationRow({ ...notification('n1'), target: value });
    const ORG = '0190f000-0000-7000-8000-00000000000a';
    const WG = '0190f000-0000-7000-8000-00000000000b';
    const TASK = '0190f000-0000-7000-8000-00000000000c';
    expect(target({ kind: 'settings' })).toBe(true);
    expect(target({ kind: 'subscriptions', subscription: TASK })).toBe(true);
    expect(target({ kind: 'task', org: ORG, task: TASK })).toBe(true);
    expect(target({ kind: 'workgroup_settings', org: ORG, wg: WG })).toBe(true);
    expect(target({ kind: 'board', level: 'workgroup', org: ORG, wg: WG })).toBe(true);
    expect(target({ kind: 'board', level: 'task', org: ORG, wg: WG, task: TASK })).toBe(true);
    for (const wrong of [
      null,
      'settings',
      { kind: 3 },
      { kind: 'route', org: ORG },
      { kind: 'toString' },
      { kind: 'task', org: ORG },
      { kind: 'org' },
      { kind: 'org', org: ORG, wg: 3 },
      { kind: 'subscriptions', subscription: '' },
      { kind: 'board', org: ORG },
      { kind: 'board', level: 'room', org: ORG },
      { kind: 'board', level: 'workgroup', org: ORG },
      { kind: 'board', level: 'task', org: ORG, wg: WG },
    ]) {
      expect(target(wrong)).toBe(false);
    }
  });

  it('sorts newest first with the ID as tie-breaker', () => {
    const rows = {
      a: notification('a1'),
      b: notification('b2'),
      c: notification('c2'),
    };
    expect(sortedRows(rows).map((row) => row.notification_id)).toEqual(['c2', 'b2', 'a1']);
  });
});

describe('unread count', () => {
  // a live frame: the row and the hub's unread count of its recipient
  const frame = (id: string, unread: unknown, overrides = {}) => ({ ...notification(id, overrides), unread });

  it('starts from the profile and shows the count of the newest frame, never counting itself', () => {
    const store = createStore();
    expect(selectUnread(store.getState())).toBe(0);
    setProfile(store, { unread_notifications: 2 });
    expect(profileUnread(store.getState())).toBe(2);
    receive(store, frame('n1', 3));
    receive(store, frame('n1', 3));
    expect(selectUnread(store.getState())).toBe(3);
    // the frame's count is the hub's, also for a read row; a frame without a count keeps the shown one
    receive(store, frame('n2', 7, { read_at: '2026-11-21T12:00:00.000Z' }));
    expect(selectUnread(store.getState())).toBe(7);
    receive(store, frame('n3', -1));
    receive(store, frame('n4', 'many'));
    receive(store, notification('n5'));
    receive(store, { nonsense: true, unread: 1 });
    expect(selectUnread(store.getState())).toBe(7);
    expect(store.getState().notifications.toasts).toEqual(['n3', 'n4', 'n5']);
    // the row is kept without the count
    expect(store.getState().notifications.rows.n1).toEqual(notification('n1'));
    // a profile copy with the same count keeps the newer count, a new count from the hub replaces it
    setProfile(store, { unread_notifications: 2, settings: {} });
    expect(selectUnread(store.getState())).toBe(7);
    setProfile(store, { unread_notifications: 5 });
    expect(selectUnread(store.getState())).toBe(5);
    setProfile(store, { unread_notifications: -1 });
    expect(selectUnread(store.getState())).toBe(0);
  });

  it('ends a notice the hub marked read by itself, with its toast and the count of the frame (ADR-4686)', () => {
    const store = createStore();
    setProfile(store, { unread_notifications: 0 });
    const login = { kind: 'subscription.attention', org_id: null, target: { kind: 'subscriptions' } };
    receive(store, frame('n1', 2, login));
    receive(store, frame('n2', 2));
    expect(store.getState().notifications.toasts).toEqual(['n1', 'n2']);
    const ended = frame('n1', 1, { ...login, read_at: '2026-11-21T13:00:00.000Z' });
    expect(applyFrame(store, 'notification', ended, 0)).toBeGreaterThan(0);
    expect(store.getState().notifications.rows.n1!.read_at).toBe('2026-11-21T13:00:00.000Z');
    expect(store.getState().notifications.rows.n2!.read_at).toBeNull();
    expect(store.getState().notifications.toasts).toEqual(['n2']);
    expect(selectUnread(store.getState())).toBe(1);
  });

  it('takes the count of the read answer when rows are marked read, one by one or all', () => {
    const store = createStore();
    setProfile(store, { unread_notifications: 1 });
    putPage(store, [notification('n1'), notification('n2'), notification('n3', { read_at: 'x' })], null);
    markRead(store, ['n1', 'n3', 'unknown'], '2026-11-21T13:00:00.000Z', { count: 4, at: null });
    expect(store.getState().notifications.rows.n1!.read_at).toBe('2026-11-21T13:00:00.000Z');
    expect(store.getState().notifications.rows.n3!.read_at).toBe('x');
    expect(selectUnread(store.getState())).toBe(4);
    // an answer without a count keeps the shown one
    markRead(store, ['n2'], 'later', null);
    expect(store.getState().notifications.rows.n2!.read_at).toBe('later');
    expect(selectUnread(store.getState())).toBe(4);
    receive(store, frame('n4', 5));
    expect(selectUnread(store.getState())).toBe(5);
    markAllRead(store, 'end', { count: 0, at: null });
    expect(selectUnread(store.getState())).toBe(0);
    expect(Object.values(store.getState().notifications.rows).every((row) => row.read_at !== null)).toBe(true);
    expect(store.getState().notifications.rows.n3!.read_at).toBe('x');
    markAllRead(store, 'again', null);
    expect(selectUnread(store.getState())).toBe(0);
  });

  it('shows the count counted last when a frame and a read answer overtake each other', () => {
    const store = createStore();
    setProfile(store, { unread_notifications: 1 });
    putPage(store, [notification('n1')], null);
    const counted = (id: string, unread: number, at: unknown) => ({ ...frame(id, unread), counted_at: at });
    receive(store, counted('n2', 1, 20));
    // the answer of a marking that counted before the frame marks its row and leaves the bell
    markRead(store, ['n1'], '2026-11-21T13:00:00.000Z', { count: 0, at: 10 });
    expect(store.getState().notifications.rows.n1!.read_at).toBe('2026-11-21T13:00:00.000Z');
    expect(selectUnread(store.getState())).toBe(1);
    markAllRead(store, 'end', { count: 0, at: 30 });
    expect(selectUnread(store.getState())).toBe(0);
    // a late frame counted before that marking adds its row and leaves the bell
    receive(store, counted('n3', 2, 25));
    expect(store.getState().notifications.rows.n3).toEqual(notification('n3'));
    expect(selectUnread(store.getState())).toBe(0);
    // a count without a time is the latest and forgets no time
    receive(store, counted('n4', 1, 'soon'));
    expect(selectUnread(store.getState())).toBe(1);
    receive(store, counted('n5', 7, 29));
    expect(selectUnread(store.getState())).toBe(1);
    receive(store, counted('n5', 2, 30));
    expect(selectUnread(store.getState())).toBe(2);
  });
});

describe('toasts and list', () => {
  it('keeps the newest toasts and dismisses them', () => {
    const store = createStore();
    for (let index = 1; index <= MAX_TOASTS + 1; index += 1) receive(store, notification(`n${index}`));
    expect(store.getState().notifications.toasts).toEqual(['n2', 'n3', 'n4']);
    dismissToast(store, 'n3');
    expect(store.getState().notifications.toasts).toEqual(['n2', 'n4']);
    const state = store.getState().notifications;
    dismissToast(store, 'n3');
    expect(store.getState().notifications).toBe(state);
  });

  it('tracks the list state', () => {
    const store = createStore();
    setListLoading(store);
    expect(store.getState().notifications.list.status).toBe('loading');
    setListError(store, 'unavailable');
    expect(store.getState().notifications.list).toEqual({ status: 'error', code: 'unavailable', nextBefore: null });
    putPage(store, [notification('n1')], 'next');
    expect(store.getState().notifications.list).toEqual({ status: 'ready', code: null, nextBefore: 'next' });
  });

  it('registers the notification frame', () => {
    const store = createStore();
    expect(frameHandlers().some((set) => set === frames)).toBe(true);
    expect(applyFrame(store, 'notification', notification('n1'), 0)).toBeGreaterThan(0);
    expect(store.getState().notifications.rows.n1).toBeDefined();
  });
});
