// U-WEB-core-subscriptions (SUB-NEED, 2026-12-01: ""nicht lesbar" darf es nicht geben"): the hub's `need` of a
// subscription becomes what is to be done – a login, a check for humans, or the platform at work – never "not
// readable"; the subscriptions that ask their owner are listed for "Needs your decision", the longest waiting first, and
// one click leads to their login; the notification `subscription.attention` names what is to be done and leads there.
import { describe, expect, it } from 'vitest';
import { KIND } from '../../../src/core/credentials/subscriptions';
import {
  asksOwner,
  listedItems,
  loadSubscriptions,
  loginPath,
  need,
  needStatus,
  ownerAsks,
  RENEW_PARAM,
  startLoginPath,
  type SubscriptionRow,
} from '../../../src/core/subscriptions/subscriptions';
import { notificationMessage, notificationTarget } from '../../../src/core/notifications/text';
import {
  isNotificationRow,
  receive,
  selectSubscriptionSignal,
  SUBSCRIPTION_KIND,
} from '../../../src/core/store/slices/notifications';
import { createStore } from '../../../src/core/store';
import { credWorld, storedRecord, SUBSCRIPTION } from '../credentials/world';

const AT = '2026-12-01T08:00:00.000Z';
const ms = Date.parse;
const id = (n: number) => `0190f000-0000-7000-8000-0000000006${String(n).padStart(2, '0')}`;
const item = (n: number, overrides: Record<string, unknown> = {}) => ({
  id: id(n),
  owner_id: 'x',
  primary: false,
  version: 1,
  epoch: 1,
  created_at: AT,
  updated_at: AT,
  reading: null,
  ...overrides,
});

describe('the need of a subscription', () => {
  it('reads the hub need and says what is to be done', () => {
    expect(need({ cause: 'token_expired', blocker: 'human_check', since: AT })).toEqual({
      cause: 'token_expired',
      blocker: 'human_check',
      since: ms(AT),
    });
    // since when the platform makes no login of its own any more; a time it cannot read never hides the need
    const failed = { cause: 'token_expired', blocker: 'login_failed', since: AT };
    expect(need({ ...failed, given_up_at: '2026-12-01T09:00:00.000Z' })).toEqual({
      ...failed,
      since: ms(AT),
      givenUpAt: ms('2026-12-01T09:00:00.000Z'),
    });
    expect(need({ ...failed, given_up_at: 'soon' })).toEqual({ ...failed, since: ms(AT) });
    expect(need({ cause: 'token_refused', blocker: null, since: AT })).toMatchObject({ blocker: null });
    // the provider refused it (`401`/`403`): its owner logs it in again
    const refused = need({ cause: 'provider_refused', blocker: 'manual', since: AT });
    expect(refused).toEqual({ cause: 'provider_refused', blocker: 'manual', since: ms(AT) });
    expect(needStatus(refused!)).toBe('login_needed');
    // as the hub lists one refused before any reading: no reading, the state of its block (`further_state`)
    const blocked = { usable: false, binding: null, release: null };
    expect(
      listedItems({
        subscriptions: [item(1, { state: blocked, need: { cause: 'provider_refused', blocker: 'manual', since: AT } })],
      }),
    ).toMatchObject([{ need: { cause: 'provider_refused', blocker: 'manual' } }]);
    for (const bad of [
      null,
      'x',
      { cause: 'unknown', blocker: null, since: AT },
      { cause: 5, blocker: null, since: AT },
      { cause: 'token_expired', blocker: 'nobody', since: AT },
      { cause: 'token_expired', blocker: 3, since: AT },
      { cause: 'token_expired', since: AT },
      { cause: 'token_expired', blocker: null, since: 'soon' },
    ])
      expect(need(bad)).toBeNull();
    const found = (blocker: string | null) => ({ cause: 'token_expired', blocker, since: 0 });
    expect(needStatus(found('human_check'))).toBe('check_needed');
    expect(needStatus(found('mailbox_missing'))).toBe('login_needed');
    expect(needStatus(found('manual'))).toBe('login_needed');
    expect(needStatus(found(null))).toBe('renewing');
    expect(['login_needed', 'check_needed'].every((status) => asksOwner(status as never))).toBe(true);
    expect(['renewing', 'logged_in', 'not_logged_in'].some((status) => asksOwner(status as never))).toBe(false);
    expect(
      listedItems({ subscriptions: [item(1, { need: { cause: 'token_expired', blocker: null, since: AT } })] }),
    ).toMatchObject([{ need: { cause: 'token_expired', blocker: null, since: ms(AT) } }]);
  });

  it('never shows "not readable": a record shows its need; one that does not open here is "not verifiable"', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [
        item(1, {
          reading: { fetched_at: AT, device_id: null, unreadable: true, windows: [] },
          need: { cause: 'token_expired', blocker: 'human_check', since: AT },
        }),
        item(2, { need: { cause: 'renewal_failed', blocker: 'mailbox_missing', since: AT } }),
        item(3, { need: { cause: 'token_refused', blocker: null, since: AT } }),
      ],
    }));
    const record = (n: number, body: unknown) =>
      storedRecord(t, KIND, body, { id: id(n) }).then((found) =>
        t.client.on(`GET /v1/subscriptions/${id(n)}`, () => ({ owner_id: t.me.id, primary: false, record: found })),
      );
    await record(1, { ...SUBSCRIPTION, name: 'Night', mailbox: { email: 'box@example.test', imap_password: 'p' } });
    await record(3, { ...SUBSCRIPTION, name: 'Spare' });
    t.client.on(`GET /v1/subscriptions/${id(2)}`, () => ({ owner_id: t.me.id, primary: false, record: {} }));
    const rows = await loadSubscriptions(t.context);
    const byKey = Object.fromEntries(rows.map((row) => [row.key, row]));
    expect(byKey[id(1)]).toMatchObject({ status: 'check_needed', mailbox: true, name: 'Night' });
    // a record that does not open takes nothing from the hub's plaintext: "not verifiable" with its code, no need, no
    // use, never asking for a login (ADR-082 section 9.14); whether it counts is the hub's verdict from the database
    expect(byKey[id(2)]).toMatchObject({
      status: 'unverifiable',
      code: 'header_invalid',
      need: null,
      use: null,
      mailbox: false,
    });
    expect(byKey[id(3)]).toMatchObject({ status: 'renewing', mailbox: false });
    expect(rows.some((row) => (row.status as string) === 'not_readable')).toBe(false);
    // who asks its owner (the line of a total counts them, tests/ui/subscriptions.test.tsx)
    expect(rows.filter((row) => asksOwner(row.status))).toHaveLength(1);
  });

  it('lists who asks the owner, the longest waiting first, and where one click leads', () => {
    const row = (key: string, status: SubscriptionRow['status'], since: number, extra: Partial<SubscriptionRow> = {}) =>
      ({
        key,
        source: 'record',
        primary: false,
        status,
        need: { cause: 'token_expired', blocker: 'manual', since },
        ...extra,
      }) as SubscriptionRow;
    const rows = [
      row('b', 'login_needed', 20),
      row('a', 'check_needed', 10),
      row('c', 'renewing', 5),
      row('d', 'logged_in', 1, { need: null }),
      row('e', 'login_needed', 20),
      row('f', 'login_needed', 0, { need: null }),
    ];
    // an older hub names none: the statuses that ask
    expect(rows.filter(ownerAsks(null)).map((found) => found.key)).toEqual(['b', 'a', 'e', 'f']);
    // never one of another owner: only its owner can log it in (ADR-1892 section 6f)
    expect(ownerAsks(null)(row('g', 'login_needed', 0, { source: 'shared' }))).toBe(false);
    // else exactly the rows the hub names (`owner_requests`), whatever their status
    expect(rows.filter(ownerAsks(['b', 'c', 'gone'])).map((found) => found.key)).toEqual(['b', 'c']);
    expect(rows.filter(ownerAsks([])).map((found) => found.key)).toEqual([]);
    expect(loginPath({ key: 'a b', source: 'record', primary: false })).toBe('/subscriptions/all?login=a%20b');
    expect(loginPath({ key: 'own', source: 'record', primary: true })).toBe(
      '/subscriptions/access#settings-credentials',
    );
    // a click that starts a login opens the own subscription's login at once ("Log in again"); every other way is
    // `loginPath`
    // of either provider: the mark names the login to open
    const own = (provider: string, renew: string) =>
      expect(startLoginPath({ key: 'own', source: 'record', primary: true, provider })).toBe(
        `/subscriptions/access?${RENEW_PARAM}=${renew}#settings-credentials`,
      );
    own('claude', '1');
    own('openai', 'openai');
    const further = (provider: string) => startLoginPath({ key: 'a b', source: 'record', primary: false, provider });
    // a further one of either provider logs in by its ID on the list: the login of "Model access" fills the primary one
    for (const provider of ['claude', 'openai']) expect(further(provider)).toBe('/subscriptions/all?login=a%20b');
    // no login of the first provider is opened for one this version does not know
    expect(startLoginPath({ key: 'own', source: 'record', primary: true, provider: 'further' })).toBe(
      '/subscriptions/access#settings-credentials',
    );
  });
});

describe('the notification of a subscription that needs its owner', () => {
  // the hub's detail and target of the row (rule E-58): blocker and subscription, its login on "My subscriptions"
  const row = (blocker: string | null, overrides: Record<string, unknown> = {}) => ({
    notification_id: 'n1',
    kind: SUBSCRIPTION_KIND,
    org_id: null,
    wg_id: null,
    task_id: null,
    ref: null,
    detail: blocker === null ? null : { blocker, subscription: id(1), cause: 'token_expired' },
    target: blocker === null ? { kind: 'subscriptions' } : { kind: 'subscriptions', subscription: id(1) },
    created_at: AT,
    read_at: null,
    ...overrides,
  });
  const names = { org: null, wg: null, task: null, subject: null, agent: null };

  it('says what is to be done and opens its login', () => {
    const check = row('human_check');
    expect(isNotificationRow(check)).toBe(true);
    expect(isNotificationRow({ ...check, kind: 'task.idle' })).toBe(false); // only account kinds have no org
    expect(notificationMessage(check, names, names)).toEqual({
      key: 'notifications.text.subscription.check',
      params: {},
    });
    expect(notificationMessage(row('manual'), names, names).key).toBe('notifications.text.subscription.login');
    expect(notificationTarget(check)).toBe(`/subscriptions/all?login=${id(1)}`);
    expect(notificationTarget(row(null))).toBe('/subscriptions');
  });

  it('a new one makes the subscriptions load again', () => {
    const store = createStore();
    expect(selectSubscriptionSignal(store.getState())).toBeNull();
    receive(store, row('manual', { notification_id: 'n1', created_at: '2026-12-01T08:00:00.000Z' }));
    receive(store, {
      ...row('manual'),
      kind: 'task.idle',
      org_id: 'o',
      target: { kind: 'org', org: 'o' },
      notification_id: 'other',
      created_at: '2026-12-02T00:00:00.000Z',
    });
    expect(selectSubscriptionSignal(store.getState())).toBe('n1');
    receive(store, row('manual', { notification_id: 'n2', created_at: '2026-12-01T09:00:00.000Z' }));
    receive(store, row('manual', { notification_id: 'n0', created_at: '2026-11-30T09:00:00.000Z' }));
    expect(selectSubscriptionSignal(store.getState())).toBe('n2');
  });
});
