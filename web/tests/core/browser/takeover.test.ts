// The steps behind "Take over the screen" (ADR-106 section 3a): the sealed `vnc.open` of a session's browser, the pass,
// the link without the password, and the progress of the device's answers.
import { describe, expect, it } from 'vitest';
import {
  offerLoginScreen,
  offerScreen,
  screenLink,
  screenPass,
  type TakeOverProgress,
  takeOverProgress,
} from '../../../src/core/browser/takeover';
import { openRequest } from '../../../src/core/crypto/request';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { checkResponseBody, type ResponseBody, validRequestBody, VNC_ENDS } from '../../../src/core/requests/bodies';
import type { RequestView } from '../../../src/core/requests/client';
import { setLog } from '../../../src/core/store/slices/orgs';
import { actor } from '../log/world';
import { taskWorld } from '../tasks/world';
import { BROWSER } from './world';

const SESSION = '0190f000-0000-7000-8000-0000000000a1';
const REQUEST = '0190f000-0000-7000-8000-0000000000b1';
const KEY = `${'A'.repeat(42)}A`;
const PASS = `${'B'.repeat(42)}E`;
const OFFER = { step: 'vnc', key: KEY, password: 'Ab3dEf7h', idle_seconds: 120 } as const;

describe('the bodies of vnc.open', () => {
  it("asks for the screen of a session's browser only, never as a follow-up", () => {
    const asked = { kind: 'session', id: SESSION, browser_id: BROWSER };
    expect(validRequestBody('vnc.open', asked, false)).toBe(true);
    expect(validRequestBody('vnc.open', asked, true)).toBe(false);
    for (const body of [
      { ...asked, kind: 'login' },
      { ...asked, kind: 'mac' },
      { ...asked, id: 'x' },
      { ...asked, browser_id: 'x' },
      { kind: 'session', browser_id: BROWSER },
      { kind: 'session', id: SESSION },
      { ...asked, owner: SESSION },
    ])
      expect(validRequestBody('vnc.open', body, false)).toBe(false);
  });

  it('asks for the screen of a login by its request, with the organization that owns the subscription', () => {
    const asked = { kind: 'login', id: REQUEST };
    expect(validRequestBody('vnc.open', asked, false)).toBe(true);
    expect(validRequestBody('vnc.open', { ...asked, owner: SESSION }, false)).toBe(true);
    expect(validRequestBody('vnc.open', asked, true)).toBe(false);
    for (const body of [{ kind: 'login' }, { ...asked, id: 'x' }, { ...asked, owner: 'x' }, { ...asked, slot: 'x' }])
      expect(validRequestBody('vnc.open', body, false)).toBe(false);
  });

  it('reads the offer, every end and a failure, and nothing else', () => {
    expect(checkResponseBody('vnc.open', OFFER)).toEqual(OFFER);
    for (const reason of VNC_ENDS) expect(checkResponseBody('vnc.open', { step: 'done', reason })).not.toBeNull();
    expect(checkResponseBody('vnc.open', { step: 'failed', code: 'no_screen' })).not.toBeNull();
    for (const body of [
      { ...OFFER, key: 'x' },
      { ...OFFER, password: 'short' },
      { ...OFFER, idle_seconds: 0 },
      { ...OFFER, port: 5900 },
      { step: 'done' },
      { step: 'done', reason: 'solved' },
      { step: 'done', reason: 'idle', login: 'x' },
      { step: 'progress', stage: 'verified' },
    ])
      expect(checkResponseBody('vnc.open', body)).toBeNull();
  });
});

describe('offerScreen', () => {
  it("seals the request to the session's device, signed by the person, with the session as its slot", async () => {
    const t = await taskWorld();
    const device = await actor('org-device');
    await t.world.admitDevice(t.me, device, [t.wg]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on('POST /v1/device-requests', (body) => ({
      request_id: (body as { envelope: { header: { id: string } } }).envelope.header.id,
      state: 'pending',
    }));
    const prepared = await offerScreen(t.context, device.id, SESSION, BROWSER);
    expect(prepared.kind).toBe('vnc.open');
    expect(t.client.of('POST /v1/device-requests').map((call) => call.body)).toEqual([
      { envelope: prepared.envelope, slot: SESSION },
    ]);
    const opened = await openRequest(device.identity.kem, prepared.envelope, t.me.identity.sigPublic());
    expect(JSON.parse(fromUtf8(opened))).toEqual({ kind: 'session', id: SESSION, browser_id: BROWSER });
    // the screen of a login: to the login's own device, with the login's request as its slot
    const login = await offerLoginScreen(t.context, prepared);
    expect(t.client.of('POST /v1/device-requests').at(-1)!.body).toEqual({
      envelope: login.envelope,
      slot: prepared.id,
    });
    const screen = await openRequest(device.identity.kem, login.envelope, t.me.identity.sigPublic());
    expect(JSON.parse(fromUtf8(screen))).toEqual({ kind: 'login', id: prepared.id });
  });
});

describe('screenPass and screenLink', () => {
  it('asks for a pass to the one request and refuses a malformed answer', async () => {
    const t = await taskWorld();
    t.client.on(`POST /v1/vnc/${REQUEST}/passes`, () => ({ pass: PASS, expires_in: 60 }));
    expect(await screenPass(t.context, REQUEST)).toBe(PASS);
    expect(t.client.of(`POST /v1/vnc/${REQUEST}/passes`)[0]!.body).toEqual({});
    for (const answer of [null, {}, { pass: 'x' }]) {
      t.client.on(`POST /v1/vnc/${REQUEST}/passes`, () => answer);
      await expect(screenPass(t.context, REQUEST)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('links exactly the form the helper takes, without the password', () => {
    // `agent_platform.screenlink.LINK`
    const form = /^dfx-agent:\/\/screen\?request=([0-9a-f-]{36})&pass=([A-Za-z0-9_-]{43})&key=([A-Za-z0-9_-]{43})$/;
    const link = screenLink(REQUEST, PASS, KEY);
    expect(form.exec(link)?.slice(1)).toEqual([REQUEST, PASS, KEY]);
    expect(link).not.toContain(OFFER.password);
  });
});

describe('takeOverProgress', () => {
  const view = (state: string, ...bodies: ResponseBody[]): RequestView => ({
    id: REQUEST,
    state,
    expiresAt: 0,
    responses: bodies.map((body, index) => ({ seq: index + 1, status: 'verified', final: false, at: 0, body })),
  });

  it.each<[string, RequestView, TakeOverProgress]>([
    ['nothing yet', view('delivered'), { step: 'waiting' }],
    ['the offer', view('delivered', OFFER), { step: 'offered', key: KEY, password: OFFER.password }],
    ['the end', view('answered', OFFER, { step: 'done', reason: 'idle' }), { step: 'ended', reason: 'idle' }],
    ['a failure', view('answered', { step: 'failed', code: 'no_screen' }), { step: 'failed', code: 'no_screen' }],
    ['the time ran out', view('expired', OFFER), { step: 'ended', reason: 'timeout' }],
    ['the hub ended it', view('failed', OFFER), { step: 'failed', code: 'request_failed' }],
    ['an end that did not verify', view('answered', OFFER), { step: 'failed', code: 'request_failed' }],
  ])('names %s', (_name, found, progress) => {
    expect(takeOverProgress(found)).toEqual(progress);
  });
});
