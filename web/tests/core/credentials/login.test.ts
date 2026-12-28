// U-WEB-credentials (WEB-10): the Claude login (relay with the code as follow-up, mailbox automation with progress and
// fallback) and the credential checks as sealed device requests, and the flow states read from the opened responses.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openRequest } from '../../../src/core/crypto/request';
import {
  AUTOMATION_FAILED,
  checkProgress,
  loginProgress,
  sendCode,
  startCheck,
  startLogin,
  startProgramLogin,
} from '../../../src/core/credentials/login';
import {
  primaryProgramDevices,
  startPrimaryProgramLogin,
  startSubscriptionLogin,
} from '../../../src/core/credentials/subscriptions';
import { Secret } from '../../../src/core/crypto/secret';
import { HubError } from '../../../src/core/net/signedFetch';
import type { OpenedResponse, RequestView } from '../../../src/core/requests/client';
import { sealed } from '../github/identity-hub';
import { orgWorld } from './org-hub';
import { credWorld, type CredWorld, MAILBOX, seed } from './world';

/** A login of the second program as its record holds it. */
const LOGIN = { token: 'program-login-not-real', email: 'team@example.com' };

function accept(t: CredWorld) {
  t.client.on('POST /v1/device-requests', (body) => {
    const id = (body as { envelope: { header: { id: string } } }).envelope.header.id;
    return { request_id: id, state: 'pending' };
  });
}

/** The world's device, online, with a runner that announced `features`. */
function announce(t: CredWorld, features: string[]) {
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

async function opened(t: CredWorld, index: number) {
  const envelope = (t.client.of('POST /v1/device-requests')[index]!.body as { envelope: never }).envelope;
  const plaintext = await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig));
  return { header: (envelope as { header: Record<string, unknown> }).header, body: JSON.parse(fromUtf8(plaintext)) };
}

const ok = (seq: number, body: unknown, final = false): OpenedResponse =>
  ({ seq, status: 'verified', final, at: 0, body }) as OpenedResponse;
const view = (state: string, responses: OpenedResponse[], id = 'r1'): RequestView => ({
  id,
  state,
  expiresAt: 0,
  responses,
});

describe('requests', () => {
  it('sends the login in both modes and the code as a follow-up of the original', async () => {
    const t = await credWorld();
    accept(t);
    const original = await startLogin(t.context, t.device.id, 'manual', 'claude@example.com');
    expect(await opened(t, 0)).toMatchObject({
      header: { kind: 'claude.login', follows: '', device: t.device.id },
      body: { mode: 'manual', email: 'claude@example.com' },
    });
    const followUp = await sendCode(t.context, original, '  abc-123#state  ');
    expect(followUp.follows).toBe(original.id);
    expect(await opened(t, 1)).toMatchObject({
      header: { kind: 'claude.login', follows: original.id },
      body: { code: 'abc-123#state' },
    });
    await startLogin(t.context, t.device.id, 'automatic', '');
    expect((await opened(t, 2)).body).toEqual({ mode: 'automatic' });
  });

  it.each(['anthropic_api_key', 'claude_subscription', 'openai_subscription', 'mailbox'] as const)(
    'sends the check of %s',
    async (kind) => {
      const t = await credWorld();
      accept(t);
      announce(t, ['login.program', 'subscriptions.addresses', 'login.program_options']);
      await startCheck(t.context, t.device.id, kind);
      const sent = await opened(t, 0);
      expect(sent.header).toMatchObject({ kind: kind === 'mailbox' ? 'mailbox.check' : 'credential.check' });
      expect(sent.body).toEqual(kind === 'mailbox' ? {} : { kind });
    },
  );

  it('sends the check of the second program’s subscription to no device whose runner does not know it', async () => {
    const t = await credWorld();
    accept(t);
    announce(t, ['login.program']);
    await expect(startCheck(t.context, t.device.id, 'openai_subscription')).rejects.toMatchObject({
      code: 'no_device_available',
    });
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(0);
    await startCheck(t.context, t.device.id, 'claude_subscription');
    expect((await opened(t, 0)).body).toEqual({ kind: 'claude_subscription' });
  });
});

describe('loginProgress', () => {
  it('follows the relay: waiting, authorize, then done from the follow-up', () => {
    expect(loginProgress(view('pending', []), null)).toEqual({ step: 'waiting' });
    const authorize = ok(1, { step: 'authorize', url: 'https://claude.ai/oauth/authorize?x=1' });
    expect(loginProgress(view('delivered', [authorize]), null)).toEqual({
      step: 'authorize',
      url: 'https://claude.ai/oauth/authorize?x=1',
      automationFailed: false,
      reason: null,
    });
    expect(loginProgress(view('delivered', [authorize]), view('pending', [], 'r2'))).toMatchObject({
      step: 'authorize',
    });
    const done = view('answered', [ok(1, { step: 'done', email: 'claude@example.com' }, true)], 'r2');
    expect(loginProgress(view('delivered', [authorize]), done)).toEqual({
      step: 'done',
      email: 'claude@example.com',
    });
    expect(loginProgress(view('answered', [ok(1, { step: 'done' }, true)]), null)).toEqual({
      step: 'done',
      email: null,
    });
  });

  it('shows the automation progress and its fallback to the relay', () => {
    const progress = ok(1, { step: 'progress', stage: 'magic_link_received' });
    expect(loginProgress(view('delivered', [progress]), null)).toEqual({
      step: 'progress',
      stage: 'magic_link_received',
    });
    const fallback = ok(2, { step: 'authorize', url: 'https://claude.ai/x', automation: 'failed' });
    expect(loginProgress(view('delivered', [progress, fallback]), null)).toEqual({
      step: 'authorize',
      url: 'https://claude.ai/x',
      automationFailed: true,
      reason: null,
    });
    expect(AUTOMATION_FAILED).toBe('login_automation_failed');
  });

  it('reports failures of the device and of the hub, and ignores unverifiable responses', () => {
    expect(loginProgress(view('answered', [ok(1, { step: 'failed', code: 'code_invalid' }, true)]), null)).toEqual({
      step: 'failed',
      code: 'code_invalid',
    });
    const authorize = ok(1, { step: 'authorize', url: 'https://claude.ai/x' });
    expect(loginProgress(view('expired', [authorize]), null)).toEqual({ step: 'failed', code: 'timeout' });
    expect(loginProgress(view('delivered', [authorize]), view('failed', [], 'r2'))).toEqual({
      step: 'failed',
      code: 'request_failed',
    });
    const forged: OpenedResponse = { seq: 2, status: 'unverifiable', code: 'signature_invalid' };
    expect(loginProgress(view('delivered', [authorize, forged]), null)).toMatchObject({ step: 'authorize' });
    // a body of another kind never reaches the flow (bodies.ts); were it there, it would count as no answer
    expect(loginProgress(view('delivered', [ok(1, { step: 'device_code' })]), null)).toEqual({ step: 'waiting' });
  });
});

describe('the second agent program’s login', () => {
  it('sends program.login with the kind of its subscription to the chosen device', async () => {
    const t = await credWorld();
    accept(t);
    const prepared = await startProgramLogin(t.context, t.device.id);
    expect(prepared.kind).toBe('program.login');
    expect(await opened(t, 0)).toMatchObject({
      header: { kind: 'program.login', follows: '', device: t.device.id },
      body: { kind: 'openai_subscription' },
    });
  });

  it("names the organization, and the record, its label and note only for a login by the record's ID", async () => {
    const { t } = await orgWorld();
    accept(t);
    const id = '0190f000-0000-7000-8000-0000000000e1';
    await startProgramLogin(t.context, t.device.id, { org: t.org });
    await startProgramLogin(t.context, t.device.id, { org: t.org, subscriptionId: id });
    const labels = { name: 'Second', note: 'for reviews' };
    await startProgramLogin(t.context, t.device.id, { org: t.org, subscriptionId: id, record: labels });
    const base = { kind: 'openai_subscription', owner: t.org };
    expect([(await opened(t, 0)).body, (await opened(t, 1)).body, (await opened(t, 2)).body]).toEqual([
      base,
      { ...base, subscription_id: id },
      { ...base, subscription_id: id, ...labels },
    ]);
    const plain = t.client.of('POST /v1/device-requests').map((call) => call.body as Record<string, unknown>);
    expect(plain.map(({ org_id, slot }) => [org_id, slot])).toEqual([
      [t.org, undefined],
      [t.org, id],
      [t.org, id],
    ]);
  });

  it('runs the primary login by hand on every device, and by itself only on one that takes the options', async () => {
    const t = await credWorld();
    accept(t);
    announce(t, ['login.program']);
    await startPrimaryProgramLogin(t.context, t.device.id, 'manual');
    await expect(startPrimaryProgramLogin(t.context, t.device.id, 'automatic')).rejects.toMatchObject({
      code: 'no_device_available',
    });
    announce(t, ['login.program', 'subscriptions.addresses', 'login.program_options']);
    await startPrimaryProgramLogin(t.context, t.device.id, 'automatic');
    announce(t, ['login.program', 'subscriptions.addresses', 'login.program_options', 'vnc']);
    await startPrimaryProgramLogin(t.context, t.device.id, 'automatic');
    // `extended`: a check for humans waits for the person, with its screen where the device can offer it
    const automatic = { kind: 'openai_subscription', mode: 'automatic', extended: true };
    expect([(await opened(t, 0)).body, (await opened(t, 1)).body, (await opened(t, 2)).body]).toEqual([
      { kind: 'openai_subscription' },
      automatic,
      { ...automatic, vnc: true },
    ]);
  });

  /** What the record holds, as the browser finds it, and why an older device may not take its login by hand (null: it
   *  may); a failed read is that error, never a verdict on the devices. */
  const RECORDS = [
    ['holds no mailbox', LOGIN, null],
    ['holds a mailbox', { ...LOGIN, mailbox: MAILBOX }, 'no_device_available'],
    ['does not open here', 'shut', 'no_device_available'],
    ['is not read', 'unread', 'unavailable'],
  ] as const;
  type Content = (typeof RECORDS)[number][1];

  /** The user's primary record with `content`. */
  async function primary(t: CredWorld, content: Content) {
    t.client.on('GET /v1/me/credentials/openai_subscription', () => {
      if (content === 'unread') throw new HubError('unavailable', 503);
      return { record: t.hub.records.get('openai_subscription')!.record };
    });
    const sealer = content === 'shut' ? { key: Secret.random() } : {};
    await seed(t, 'openai_subscription', typeof content === 'string' ? LOGIN : content, sealer);
  }

  it.each(RECORDS)('preselects a device that keeps the mailbox: the own record %s', async (...row) => {
    const [, content, refused] = row;
    const t = await credWorld();
    await primary(t, content);
    const old = ['login.program', 'subscriptions.addresses'];
    // the hub's device for a plain login does not take the options
    announce(t, old);
    const kept = { preselected: t.device.id, parallel: false, cause: null };
    if (refused === null) expect(await primaryProgramDevices(t.context)).toMatchObject(kept);
    else if (refused === 'unavailable')
      await expect(primaryProgramDevices(t.context)).rejects.toMatchObject({ code: refused });
    else expect(await primaryProgramDevices(t.context)).toMatchObject({ preselected: null, cause: 'device_outdated' });
    // ... and the one it names for a login with options does
    const device = { device_id: t.device.id, kind: 'platform', org_id: t.org, wg_ids: [t.wg], online: true };
    t.client.on('GET /v1/me/devices', (_body, target) => {
      const able = target.includes('purpose=program_parallel');
      const features = able ? [...old, 'login.program_options'] : old;
      return { devices: [{ ...device, last_seen_at: null, features }] };
    });
    if (refused === 'no_device_available')
      expect(await primaryProgramDevices(t.context)).toMatchObject({ ...kept, parallel: true });
    // a device that takes the options anyway: the record is not asked for
    announce(t, [...old, 'login.program_options']);
    expect(await primaryProgramDevices(t.context)).toMatchObject({ ...kept, parallel: true });
  });

  it.each(RECORDS)('by hand reaches an older device only when it loses no mailbox: the own one %s', async (...row) => {
    const [, content, refused] = row;
    const older = refused === null;
    const t = await credWorld();
    accept(t);
    await primary(t, content);
    announce(t, ['login.program', 'subscriptions.addresses']);
    const start = startPrimaryProgramLogin(t.context, t.device.id, 'manual');
    if (older) await start;
    else await expect(start).rejects.toMatchObject({ code: refused });
    // a device that takes the options keeps the mailbox and is asked in the same plain form
    announce(t, ['login.program', 'subscriptions.addresses', 'login.program_options']);
    await startPrimaryProgramLogin(t.context, t.device.id, 'manual');
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(older ? 2 : 1);
    expect((await opened(t, 0)).body).toEqual({ kind: 'openai_subscription' });
  });

  it.each(RECORDS)('... and so does the login of a listed one: an organization’s %s', async (...row) => {
    const [, content, refused] = row;
    const older = refused === null;
    const { t, hub, key } = await orgWorld();
    accept(t);
    const id = '0190f000-0000-7000-8000-0000000000e1';
    const extra = { kind: 'openai_subscription', primary: true };
    const owned = { id, owner: t.org, kind: extra.kind, key: content === 'shut' ? Secret.random() : key };
    const record = await sealed(t, { ...owned, body: typeof content === 'string' ? LOGIN : content });
    hub.rows.set(id, { ...extra, record, version: 1, reading: null, owner: t.org });
    if (content === 'unread') hub.failGet.set(id, new HubError('unavailable', 503));
    for (const plain of [true, false]) {
      const input = { program: 'openai', subscriptionId: id, mode: 'manual', ...(plain && { plain }) } as const;
      const start = startSubscriptionLogin(t.context, t.device.id, input, false, t.org);
      if (older) await start;
      else await expect(start).rejects.toMatchObject({ code: refused });
      await startSubscriptionLogin(t.context, t.device.id, input, true, t.org);
    }
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(older ? 4 : 2);
  });

  it("names the user's own further record without an owner", async () => {
    const t = await credWorld();
    accept(t);
    const id = '0190f000-0000-7000-8000-0000000000e1';
    await startProgramLogin(t.context, t.device.id, { subscriptionId: id });
    expect((await opened(t, 0)).body).toEqual({ kind: 'openai_subscription', subscription_id: id });
    const [sent] = t.client.of('POST /v1/device-requests').map((call) => call.body as Record<string, unknown>);
    expect([sent!.slot, 'org_id' in sent!]).toEqual([id, false]);
  });

  it('reads waiting, the address with or without a code, done, failures and hub ends', () => {
    const progress = (found: RequestView) => loginProgress(found, null);
    const address = { step: 'authorize', automationFailed: false, reason: null };
    const url = 'https://auth.example.com/codex/device';
    expect(progress(view('pending', []))).toEqual({ step: 'waiting' });
    const coded = ok(1, { step: 'authorize', url, user_code: 'ABCD-1234' });
    expect(progress(view('delivered', [coded]))).toEqual({ ...address, url, userCode: 'ABCD-1234' });
    const plain = ok(1, { step: 'authorize', url });
    expect(progress(view('delivered', [plain]))).toEqual({ ...address, url });
    expect(progress(view('answered', [coded, ok(2, { step: 'done' }, true)]))).toEqual({
      step: 'done',
      email: null,
    });
    const failed = ok(2, { step: 'failed', code: 'login_cli_failed' }, true);
    expect(progress(view('answered', [coded, failed]))).toEqual({ step: 'failed', code: 'login_cli_failed' });
    // a hub state that ended the request without a final answer wins over a shown address
    expect(progress(view('expired', [coded]))).toEqual({ step: 'failed', code: 'timeout' });
    expect(progress(view('failed', []))).toEqual({ step: 'failed', code: 'request_failed' });
    // an unverifiable response counts as none
    const forged: OpenedResponse = { seq: 2, status: 'unverifiable', code: 'signature_invalid' };
    expect(progress(view('delivered', [plain, forged]))).toMatchObject({ step: 'authorize' });
    expect(progress(view('delivered', [forged]))).toEqual({ step: 'waiting' });
  });
});

describe('checkProgress', () => {
  it('reads valid, invalid, failures and hub ends', () => {
    expect(checkProgress(view('pending', []))).toEqual({ step: 'waiting' });
    expect(checkProgress(view('answered', [ok(1, { step: 'done', valid: true }, true)]))).toEqual({
      step: 'done',
      valid: true,
    });
    expect(checkProgress(view('answered', [ok(1, { step: 'done', valid: false }, true)]))).toEqual({
      step: 'done',
      valid: false,
    });
    expect(checkProgress(view('answered', [ok(1, { step: 'failed', code: 'credential_missing' }, true)]))).toEqual({
      step: 'failed',
      code: 'credential_missing',
    });
    expect(checkProgress(view('expired', []))).toEqual({ step: 'failed', code: 'timeout' });
  });
});
