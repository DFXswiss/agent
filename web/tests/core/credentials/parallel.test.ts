// U-WEB-credentials (KOR-73, ADR-100): subscriptions logged in side by side – the own mailbox of a subscription in its
// sealed record (only the address leaves), the record written before its login, the login with `extended`, its slot
// and the data of a new account, several logins at once, the human check (`verify`, click, relay), the reason of a
// fallback, the check of the own mailbox, and the bodies and the `slot` of the request client. What both agent programs
// share runs for each of them (`PROGRAMS`, the owner's order of 2026-12-27).
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openRequest } from '../../../src/core/crypto/request';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  loginProgress,
  screenOffered,
  sendClick,
  sendCode,
  sendRelay,
  startCheck,
} from '../../../src/core/credentials/login';
import {
  addSubscriptions,
  createSubscription,
  finishLogin,
  isMailbox,
  isSubscriptionRecord,
  loadSubscriptions,
  MAX_BATCH,
  newRecordBody,
  setSubscriptionMailbox,
  RATE_RETRY_FALLBACK_S,
  START_ATTEMPTS,
  START_REQUESTS,
  START_REQUESTS_PER_MINUTE,
  START_SPACING_MS,
  startSubscriptionLogin,
  parallelAvailable,
  PROGRAMS,
  subscriptionDevices,
} from '../../../src/core/credentials/subscriptions';
import { checkLoginPicture, checkResponseBody, isAccount, validRequestBody } from '../../../src/core/requests/bodies';
import type { OpenedResponse, RequestView } from '../../../src/core/requests/client';
import { prepareRequest, submitRequest } from '../../../src/core/requests/client';
import { A, B, body, ORG, world } from './sub-hub';

const MAILBOX = {
  imap_host: 'imap.example.com',
  imap_port: 993,
  imap_user: 'sub3@example.com',
  imap_password: 'mailbox-password-of-a-test',
  email: 'sub3@example.com',
};
const IMAGE = { width: 960, height: 600, data: '/9j/4AAQSkZJRgABAQ==' };

/** What tells the programs apart in these tests: what a device announces, the kind of the record and the request's own
 *  fields. */
const OF = {
  claude: { plain: ['subscriptions'], options: 'subscriptions.parallel', kind: 'claude_subscription', base: {} },
  openai: {
    plain: ['login.program'],
    options: 'login.program_options',
    kind: 'openai_subscription',
    base: { kind: 'openai_subscription' },
  },
} as const;
const stored = (program: 'claude' | 'openai', extra: Record<string, unknown>) =>
  program === 'claude' ? body(extra) : { token: 'program-token-not-real', kind: 'oauth_login', ...extra };

type World = Awaited<ReturnType<typeof world>>;

function devices(t: World['t'], features: string[]) {
  t.client.on('GET /v1/me/devices', () => ({
    devices: [
      {
        device_id: t.device.id,
        kind: 'platform',
        org_id: t.org,
        wg_ids: [t.wg],
        online: true,
        last_seen_at: null,
        features,
      },
    ],
  }));
}

function accept(t: World['t']) {
  t.client.on('POST /v1/device-requests', (sent) => ({
    request_id: (sent as { envelope: { header: { id: string } } }).envelope.header.id,
    state: 'pending',
  }));
}

async function sent(t: World['t']) {
  const found = [];
  for (const call of t.client.of('POST /v1/device-requests')) {
    const { envelope, ...plain } = call.body as { envelope: never };
    const opened = await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig));
    found.push({ plain, body: JSON.parse(fromUtf8(opened)) as Record<string, unknown> });
  }
  return found;
}

const ok = (seq: number, content: unknown, final = false): OpenedResponse =>
  ({ seq, status: 'verified', final, at: 0, body: content }) as OpenedResponse;
const view = (state: string, responses: OpenedResponse[]): RequestView => ({
  id: 'r1',
  state,
  expiresAt: 0,
  responses,
});

describe('the own mailbox', () => {
  it('belongs to the record form and only its address is listed', async () => {
    expect(isMailbox(MAILBOX)).toBe(true);
    for (const bad of [
      null,
      { ...MAILBOX, extra: 1 },
      { ...MAILBOX, imap_host: 'a b' },
      { ...MAILBOX, imap_port: 0 },
      { ...MAILBOX, imap_port: 65536 },
      { ...MAILBOX, imap_port: 1.5 },
      { ...MAILBOX, imap_user: '' },
      { ...MAILBOX, imap_password: '' },
      { ...MAILBOX, imap_password: 'x'.repeat(1025) },
      { ...MAILBOX, imap_host: 1 },
      { ...MAILBOX, imap_user: 1 },
      { ...MAILBOX, imap_password: 1 },
      { ...MAILBOX, email: 1 },
      { ...MAILBOX, email: 'no' },
      { ...MAILBOX, email: `${'a'.repeat(64)}@${'b'.repeat(190)}.com` },
    ])
      expect(isMailbox(bad)).toBe(false);
    expect(isSubscriptionRecord(body({ mailbox: MAILBOX }))).toBe(true);
    expect(isSubscriptionRecord(body({ mailbox: { ...MAILBOX, imap_port: 'x' } }))).toBe(false);
    const { t, hub } = await world();
    await hub.add(A, body({ name: 'Own', mailbox: MAILBOX }));
    await hub.add(B, body({ name: 'Single' }));
    const found = await loadSubscriptions(t.context);
    expect(Object.fromEntries(found.map((item) => [item.id, item.mailbox]))).toEqual({
      [A]: MAILBOX.email,
      [B]: null,
    });
    expect(JSON.stringify(found)).not.toContain(MAILBOX.imap_password);
  });

  it.each(PROGRAMS)('is set, replaced and removed as a new version, never malformed (%s)', async (program) => {
    const { t, hub } = await world();
    await hub.add(A, stored(program, { name: 'Own' }), { kind: OF[program].kind });
    await setSubscriptionMailbox(t.context, A, MAILBOX);
    expect((await hub.opened(A)).mailbox).toEqual(MAILBOX);
    await setSubscriptionMailbox(t.context, A, { ...MAILBOX, imap_port: 143 });
    expect((await hub.opened(A)).mailbox).toMatchObject({ imap_port: 143 });
    await setSubscriptionMailbox(t.context, A, null);
    expect('mailbox' in (await hub.opened(A))).toBe(false);
    expect(() => setSubscriptionMailbox(t.context, A, { ...MAILBOX, email: 'no' })).toThrow();
  });

  it('is checked on the device with the subscription named', async () => {
    const { t } = await world();
    accept(t);
    await startCheck(t.context, t.device.id, 'mailbox', A);
    expect((await sent(t))[0]!.body).toEqual({ subscription_id: A });
    expect(validRequestBody('mailbox.check', { subscription_id: 'x' }, false)).toBe(false);
    expect(validRequestBody('mailbox.check', { other: A }, false)).toBe(false);
    // KOR-74's mailbox body and the subscription are one or the other, never both
    expect(validRequestBody('mailbox.check', { mailbox: {}, subscription_id: A }, false)).toBe(false);
    expect(validRequestBody('mailbox.check', { mailbox: {} }, false)).toBe(true);
  });
});

describe('the record before its login', () => {
  it('holds label, note, address, mailbox and use; nothing more', () => {
    expect(newRecordBody({ name: ' Team ', note: ' ', email: ' ' })).toEqual({
      email: null,
      kind: 'oauth_login',
      name: 'Team',
    });
    expect(
      newRecordBody({ name: 'Team', note: 'n', email: 'a@example.com', mailbox: MAILBOX, orgs: [ORG, ORG] }),
    ).toEqual({
      email: 'a@example.com',
      kind: 'oauth_login',
      name: 'Team',
      note: 'n',
      mailbox: MAILBOX,
      use: { pool: false, orgs: [ORG] },
    });
    // without a name it is titled by its address
    expect(newRecordBody({ name: ' ' })).toEqual({ email: null, kind: 'oauth_login' });
    expect(() => newRecordBody({ name: 'x'.repeat(65) })).toThrow();
  });

  it('is written with version 0 expected and the mirror of its use', async () => {
    const { t, hub } = await world();
    await createSubscription(t.context, A, { name: 'Team', orgs: [ORG] });
    expect(hub.puts.at(-1)!.body).toMatchObject({ expected_version: 0, use: { pool: false, orgs: [ORG] } });
    await createSubscription(t.context, B, { name: 'Other' });
    expect(hub.puts.at(-1)!.body.use).toEqual({ pool: false, orgs: [] });
    expect(await hub.opened(B)).toEqual({ email: null, kind: 'oauth_login', name: 'Other' });
    // a retry after the write went through leaves the record as it is
    const writes = hub.puts.length;
    await createSubscription(t.context, B, { name: 'Changed' });
    expect(hub.puts).toHaveLength(writes);
    expect(await hub.opened(B)).toMatchObject({ name: 'Other' });
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(createSubscription(t.context, A, { name: 'x' })).rejects.toMatchObject({ code: 'unauthorized' });
  });
});

describe.each(PROGRAMS)('the parallel login (%s)', (program) => {
  const { plain, options, base, kind } = OF[program];
  const second = program === 'openai';
  const of = second ? { program } : {};
  /** The device of this provider's logins in a batch. */
  const at = (device: string, screen = false) => ({ [program]: { device, screen } });

  it('names the device that runs logins side by side', async () => {
    const { t } = await world();
    devices(t, [...plain]);
    expect((await subscriptionDevices(t.context, program)).parallel).toBe(false);
    devices(t, [...plain, options]);
    expect(await subscriptionDevices(t.context, program)).toMatchObject({ preselected: t.device.id, parallel: true });
    devices(t, [options]);
    expect(await subscriptionDevices(t.context, program)).toMatchObject({ preselected: null, parallel: false });
    expect(await parallelAvailable(t.context, program)).toBe(false);
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    expect(await parallelAvailable(t.context, program)).toBeNull();
    devices(t, [...plain, options]);
    expect(await parallelAvailable(t.context, program)).toBe(true);
    // an offline device and a device that announces nothing do not count
    t.client.on('GET /v1/me/devices', () => ({
      devices: [
        {
          device_id: t.device.id,
          kind: 'platform',
          org_id: t.org,
          wg_ids: [t.wg],
          online: false,
          last_seen_at: null,
          features: [...plain, options],
        },
        { device_id: t.device.id, kind: 'platform', org_id: t.org, wg_ids: [t.wg], online: true, last_seen_at: null },
      ],
    }));
    expect(await parallelAvailable(t.context, program)).toBe(false);
  });

  it('names the device that offers the screen of a check for humans', async () => {
    const { t } = await world();
    devices(t, [...plain, options]);
    expect((await subscriptionDevices(t.context, program)).screen).toBe(false);
    devices(t, [...plain, options, 'vnc']);
    expect((await subscriptionDevices(t.context, program)).screen).toBe(true);
  });

  it('asks for the screen with an automatic login on such a device only', async () => {
    const { t } = await world();
    accept(t);
    const automatic = { mode: 'automatic' as const, email: 'x@example.com', account: { name: 'Ada' } };
    const own = { ...of, ...automatic, create: { name: 'Team', mailbox: MAILBOX }, ownMailbox: true };
    await startSubscriptionLogin(t.context, t.device.id, { ...own, subscriptionId: A, screen: true }, true);
    await startSubscriptionLogin(t.context, t.device.id, { ...own, subscriptionId: B, screen: false }, true);
    await startSubscriptionLogin(
      t.context,
      t.device.id,
      { ...of, subscriptionId: A, mode: 'manual', screen: true },
      true,
    );
    const bodies = (await sent(t)).map((item) => item.body);
    expect(bodies.map((item) => [item.mode, item.vnc])).toEqual([
      ['automatic', true],
      ['automatic', undefined],
      ['manual', undefined],
    ]);
    const entries = [{ record: { name: 'One', mailbox: MAILBOX } }, { record: { name: 'Two' } }];
    const both = entries.map((entry) => ({ ...of, ...entry }));
    await addSubscriptions(t.context, at(t.device.id, true), both, { wait: async () => undefined });
    const batch = (await sent(t)).slice(3).map((item) => [item.body.mode, item.body.vnc]);
    expect(batch).toEqual([
      ['automatic', true],
      ['manual', undefined],
    ]);
  });

  it('sends the automatic login with extended, slot, the new account and what the record holds', async () => {
    const { t, hub } = await world();
    accept(t);
    await startSubscriptionLogin(
      t.context,
      t.device.id,
      {
        ...of,
        subscriptionId: A,
        mode: 'manual',
        email: ' sub3@example.com ',
        create: { name: 'Team', mailbox: MAILBOX },
        account: { name: ' Ada ', birth_date: '1990-04-01', consents: ['terms', 'age', 'terms'] },
        ownMailbox: true,
      },
      true,
    );
    await startSubscriptionLogin(
      t.context,
      t.device.id,
      { ...of, subscriptionId: B, mode: 'manual', email: 'x@example.com', account: { name: 'Bo', consents: [] } },
      true,
    );
    await startSubscriptionLogin(t.context, t.device.id, { ...of, subscriptionId: B, mode: 'manual' }, true);
    // the first program's record is written before its login; the second one's device stores it with the login
    if (second) expect(hub.puts).toEqual([]);
    else expect((await hub.opened(A)).mailbox).toEqual(MAILBOX);
    const [automatic, manual, again] = await sent(t);
    expect(automatic).toEqual({
      plain: { slot: A },
      body: {
        ...base,
        ...(second && { name: 'Team', mailbox: MAILBOX }),
        mode: 'automatic',
        subscription_id: A,
        extended: true,
        email: 'sub3@example.com',
        account: { name: 'Ada', birth_date: '1990-04-01', consents: ['terms', 'age'] },
      },
    });
    // a manual login carries neither the address nor an account
    const byHand = { ...base, mode: 'manual', subscription_id: B, extended: true };
    expect(manual!.body).toEqual(byHand);
    expect(again).toEqual({ plain: { slot: B }, body: byHand });
  });

  it('has its use once the login is done', async () => {
    const { t, hub } = await world();
    accept(t);
    const input = { ...of, subscriptionId: A, mode: 'manual' as const, create: { name: 'Team', orgs: [ORG] } };
    await startSubscriptionLogin(t.context, t.device.id, input, true);
    // the device stores the login
    const before = second ? { name: 'Team' } : await hub.opened(A);
    await hub.add(A, stored(program, before), { kind });
    await finishLogin(t.context, input);
    expect(await hub.opened(A)).toMatchObject({ name: 'Team', use: { pool: false, orgs: [ORG] } });
    const writes = hub.puts.length;
    await finishLogin(t.context, { ...of, subscriptionId: A, mode: 'manual' });
    expect(hub.puts).toHaveLength(writes);
  });

  it('refuses what needs the new path on an older device', async () => {
    const { t } = await world();
    accept(t);
    for (const input of [
      { subscriptionId: A, mode: 'manual' as const, ownMailbox: true },
      { subscriptionId: A, mode: 'manual' as const, create: { name: 'x', mailbox: MAILBOX } },
      { subscriptionId: A, mode: 'automatic' as const, account: { name: 'x' } },
    ])
      await expect(startSubscriptionLogin(t.context, t.device.id, { ...of, ...input })).rejects.toMatchObject({
        code: 'no_device_available',
      });
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(0);
  });

  it('starts several logins one after another, paced, each with its own outcome', async () => {
    const { t, hub } = await world();
    accept(t);
    const waits: number[] = [];
    const reported: string[] = [];
    // every request of the batch, the record ones the test hub answers included
    const asked: string[] = [];
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      asked.push(`${method} ${target}`);
      return request(method, target, options);
    }) as typeof t.client.request;
    const started = await addSubscriptions(
      t.context,
      at(t.device.id),
      [
        { ...of, record: { name: 'One', mailbox: MAILBOX, orgs: [ORG] }, account: { name: 'Ada' } },
        { ...of, record: { name: 'Two' } },
        { ...of, record: { name: 'x'.repeat(65) } },
      ],
      {
        wait: async (ms) => void waits.push(ms),
        onStarted: (item) => void reported.push(item.subscriptionId),
      },
    );
    // each start reported as it is known, in order
    expect(reported).toEqual(started.map((item) => item.subscriptionId));
    // a pause between two starts (2026-12-04, batches of up to 200): a start is at most START_REQUESTS requests, and
    // the starts stay at 150 requests a minute, a quarter of the hub's 600 per browser session
    expect(waits).toEqual([START_SPACING_MS, START_SPACING_MS]);
    expect(START_SPACING_MS).toBe((START_REQUESTS * 60_000) / START_REQUESTS_PER_MINUTE);
    expect([START_REQUESTS, START_REQUESTS_PER_MINUTE, START_SPACING_MS]).toEqual([5, 150, 2000]);
    // a start: at most four requests here (record read, own keys, record written, login posted) and the first read of
    // its row (`watchRequest`) - START_REQUESTS; the third entry is refused after the read of its record, or before
    // any request where no record is written first
    const methods = asked.map((item) => item.split(' ')[0]);
    const start = second ? ['POST'] : ['GET', 'GET', 'PUT', 'POST'];
    expect(start.length).toBeLessThanOrEqual(START_REQUESTS - 1);
    expect(methods).toEqual([...start, ...start, ...(second ? [] : ['GET'])]);
    expect(MAX_BATCH).toBe(200);
    expect(started.map((item) => ('prepared' in item ? 'started' : item.error))).toEqual([
      'started',
      'started',
      second ? 'params_invalid' : 'invalid_argument',
    ]);
    const bodies = (await sent(t)).map((item) => item.body);
    expect(bodies.map((item) => item.mode).sort()).toEqual(['automatic', 'manual']);
    expect(bodies.find((item) => item.mode === 'automatic')).toMatchObject({ account: { name: 'Ada' } });
    expect(hub.rows.size).toBe(second ? 0 : 2);
    // once the dialog is closed (`active` false) no further login starts
    let open = true;
    const entries = [
      { ...of, record: { name: 'A' } },
      { ...of, record: { name: 'B' } },
    ];
    const posted = t.client.of('POST /v1/device-requests').length;
    const stopped = await addSubscriptions(t.context, at(t.device.id), entries, {
      wait: async () => undefined,
      onStarted: () => void (open = false),
      active: () => open,
    });
    expect(stopped).toHaveLength(1);
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(posted + 1);
  });

  it('starts a login the hub refuses for the rate again after its Retry-After, three attempts in all', async () => {
    const { t, hub } = await world();
    accept(t);
    const request = t.client.request.bind(t.client);
    let refusals: HubError[] = [];
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      if (method === 'POST' && target === '/v1/device-requests' && refusals.length > 0) throw refusals.shift();
      return request(method, target, options);
    }) as typeof t.client.request;
    const waits: number[] = [];
    const wait = async (ms: number) => void waits.push(ms);
    // refused twice (once with Retry-After 3 s, once without): started at the third attempt, its record written once
    refusals = [new HubError('rate_limited', 429, null, 3), new HubError('rate_limited', 429)];
    const [first] = await addSubscriptions(t.context, at(t.device.id), [{ ...of, record: { name: 'One' } }], { wait });
    expect('prepared' in first!).toBe(true);
    expect(waits).toEqual([3000, RATE_RETRY_FALLBACK_S * 1000]);
    expect(hub.rows.size).toBe(second ? 0 : 1);
    // refused START_ATTEMPTS times: the row fails with the code; another refusal fails it at once
    refusals = Array.from({ length: START_ATTEMPTS }, () => new HubError('rate_limited', 429, null, 1));
    const [limited] = await addSubscriptions(t.context, at(t.device.id), [{ ...of, record: { name: 'Two' } }], {
      wait,
    });
    expect(limited).toMatchObject({ error: 'rate_limited' });
    refusals = [new HubError('forbidden', 403)];
    waits.length = 0;
    const [refused] = await addSubscriptions(t.context, at(t.device.id), [{ ...of, record: { name: 'Three' } }], {
      wait,
    });
    expect(refused).toMatchObject({ error: 'forbidden' });
    expect(waits).toEqual([]);
  });
});

describe('the check for humans', () => {
  it.each(PROGRAMS)('sends clicks as fractions of the picture, and the relay (%s)', async (program) => {
    const { t } = await world();
    accept(t);
    const input = { program, subscriptionId: A, mode: 'manual' as const };
    const original = await startSubscriptionLogin(t.context, t.device.id, input, true);
    expect(original.slot).toBe(A);
    const click = await sendClick(t.context, original, 1.5, -0.2);
    expect(click.follows).toBe(original.id);
    await sendClick(t.context, original, 0.25, 0.5);
    await sendRelay(t.context, original);
    // only the first program takes a code back; the second one's is confirmed at its address
    const code = sendCode(t.context, original, 'abc');
    if (program === 'claude') await code;
    else await expect(code).rejects.toMatchObject({ code: 'params_invalid' });
    const found = await sent(t);
    expect(found.slice(1).map((item) => item.body)).toEqual([
      { click: { x: 1, y: 0 } },
      { click: { x: 0.25, y: 0.5 } },
      { relay: true },
      ...(program === 'claude' ? [{ code: 'abc' }] : []),
    ]);
    expect(found.slice(1).every((item) => !('slot' in item.plain))).toBe(true);
  });

  it('reads the newest frame with its relayed picture and the reason of a fallback', () => {
    const verify = (frame: number) => ok(frame, { step: 'verify', frame });
    const relayed = (frame: number): RequestView => ({
      ...view('delivered', [verify(1), verify(2)]),
      picture: { frame, image: IMAGE },
    });
    expect(loginProgress(relayed(2), null)).toEqual({ step: 'verify', frame: 2, image: IMAGE });
    // the picture of another frame, or none (also an older hub's view without the field): the check waits for it
    expect(loginProgress(relayed(1), null)).toEqual({ step: 'verify', frame: 2, image: null });
    expect(loginProgress(view('delivered', [verify(1), verify(2)]), null)).toEqual({
      step: 'verify',
      frame: 2,
      image: null,
    });
    const fallback = ok(3, {
      step: 'authorize',
      url: 'https://claude.ai/x',
      automation: 'failed',
      reason: 'human_check',
    });
    expect(loginProgress(view('delivered', [verify(1), fallback]), null)).toMatchObject({
      step: 'authorize',
      reason: 'human_check',
    });
  });

  it('offers the screen while a check waits whose device has one', () => {
    const waits = (available: boolean) => ok(1, { step: 'needs_human', vnc_available: available });
    const verify = ok(2, { step: 'verify', frame: 1 });
    // the check waits before its first picture
    expect(loginProgress(view('delivered', [waits(true)]), null)).toEqual({ step: 'verify', frame: 0, image: null });
    expect(screenOffered(view('delivered', [waits(true)]))).toBe(true);
    expect(screenOffered(view('delivered', [waits(true), verify]))).toBe(true);
    expect(screenOffered(view('delivered', [waits(false), verify]))).toBe(false);
    expect(screenOffered(view('delivered', [verify]))).toBe(false);
  });
});

describe('bodies', () => {
  it('ask for the screen of a check with an automatic login and read that one waits', () => {
    const login = (content: unknown) => validRequestBody('claude.login', content, false);
    expect(login({ mode: 'automatic', extended: true, vnc: true })).toBe(true);
    expect(login({ mode: 'automatic', extended: true, vnc: false })).toBe(false);
    const response = (content: unknown) => checkResponseBody('claude.login', content);
    expect(response({ step: 'needs_human', vnc_available: true })).not.toBeNull();
    expect(response({ step: 'needs_human', vnc_available: false })).not.toBeNull();
    for (const bad of [
      { step: 'needs_human' },
      { step: 'needs_human', vnc_available: 'yes' },
      { step: 'needs_human', vnc_available: true, password: 'x' },
    ])
      expect(response(bad)).toBeNull();
  });

  it('accept the new follow-ups, accounts and responses of the contracts and nothing else', () => {
    const login = (content: unknown, followUp = false) => validRequestBody('claude.login', content, followUp);
    expect(login({ click: { x: 0, y: 1 } }, true)).toBe(true);
    expect(login({ relay: true }, true)).toBe(true);
    for (const bad of [
      { click: { x: 2, y: 0 } },
      { click: { x: '0', y: 0 } },
      { click: { x: 0 } },
      { click: 'x' },
      { click: { x: 0, y: 0 }, code: 'a' },
      { relay: false },
      { relay: true, code: 'a' },
    ])
      expect(login(bad, true)).toBe(false);
    expect(login({ mode: 'automatic', extended: true, account: { name: 'Ada', consents: ['marketing'] } })).toBe(true);
    expect(login({ mode: 'manual', extended: false })).toBe(false);
    expect(login({ mode: 'manual', account: { name: 'Ada' } })).toBe(false);
    expect(isAccount({ name: 'Ada', birth_date: '1990-04-01', consents: ['terms', 'age', 'marketing'] })).toBe(true);
    for (const bad of [
      null,
      { name: '' },
      { name: 'Ada', extra: 1 },
      { name: 'Ada', birth_date: '01.04.1990' },
      { name: 'Ada', consents: 'terms' },
      { name: 'Ada', consents: ['payment'] },
      { name: 'Ada', consents: ['terms', 'terms'] },
    ])
      expect(isAccount(bad)).toBe(false);
    const response = (content: unknown) => checkResponseBody('claude.login', content);
    expect(response({ step: 'verify', frame: 1 })).not.toBeNull();
    expect(response({ step: 'authorize', url: 'https://claude.ai/x', reason: 'unknown_page' })).not.toBeNull();
    expect(response({ step: 'progress', stage: 'verified' })).not.toBeNull();
    for (const bad of [
      // a stored response never carries the picture (ADR-100 amendment of 2026-12-12)
      { step: 'verify', frame: 1, image: IMAGE },
      { step: 'verify', frame: 0 },
      { step: 'verify', frame: 101 },
      { step: 'authorize', url: 'https://claude.ai/x', reason: 'solved' },
    ])
      expect(response(bad)).toBeNull();
    expect(checkLoginPicture({ frame: 1, image: IMAGE })).toEqual({ frame: 1, image: IMAGE });
    for (const bad of [
      null,
      { frame: 1 },
      { step: 'verify', frame: 1, image: IMAGE },
      { frame: 0, image: IMAGE },
      { frame: 1, image: { ...IMAGE, width: 0 } },
      { frame: 1, image: { ...IMAGE, height: 5000 } },
      { frame: 1, image: { ...IMAGE, data: 'a' } },
      { frame: 1, image: { ...IMAGE, data: 'no spaces' } },
      { frame: 1, image: { ...IMAGE, extra: 1 } },
      { frame: 1, image: 'x' },
    ])
      expect(checkLoginPicture(bad)).toBeNull();
  });
});

describe('the request client', () => {
  it('posts the slot of a root and refuses it on a follow-up', async () => {
    const { t } = await world();
    accept(t);
    const root = await prepareRequest(t.context, {
      device: t.device.id,
      kind: 'claude.login',
      body: { mode: 'manual' },
      slot: A,
    });
    expect(root.slot).toBe(A);
    await submitRequest(t.context, root);
    expect(t.client.of('POST /v1/device-requests')[0]!.body).toEqual({ envelope: root.envelope, slot: A });
    await expect(
      prepareRequest(t.context, {
        device: t.device.id,
        kind: 'claude.login',
        body: { code: 'x' },
        follows: root,
        slot: A,
      }),
    ).rejects.toMatchObject({ code: 'request_invalid' });
  });
});
