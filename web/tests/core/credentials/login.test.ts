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
  programLoginProgress,
  sendCode,
  startCheck,
  startLogin,
  startProgramLogin,
} from '../../../src/core/credentials/login';
import type { OpenedResponse, RequestView } from '../../../src/core/requests/client';
import { credWorld, type CredWorld } from './world';

function accept(t: CredWorld) {
  t.client.on('POST /v1/device-requests', (body) => {
    const id = (body as { envelope: { header: { id: string } } }).envelope.header.id;
    return { request_id: id, state: 'pending' };
  });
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
    const original = await startLogin(t.context, t.device.id, 'manual');
    expect(await opened(t, 0)).toMatchObject({
      header: { kind: 'claude.login', follows: '', device: t.device.id },
      body: { mode: 'manual' },
    });
    const followUp = await sendCode(t.context, original, '  abc-123#state  ');
    expect(followUp.follows).toBe(original.id);
    expect(await opened(t, 1)).toMatchObject({
      header: { kind: 'claude.login', follows: original.id },
      body: { code: 'abc-123#state' },
    });
    await startLogin(t.context, t.device.id, 'automatic');
    expect((await opened(t, 2)).body).toEqual({ mode: 'automatic' });
  });

  it('sends the checks of the API key, the subscription and the mailbox', async () => {
    const t = await credWorld();
    accept(t);
    await startCheck(t.context, t.device.id, 'anthropic_api_key');
    await startCheck(t.context, t.device.id, 'claude_subscription');
    await startCheck(t.context, t.device.id, 'mailbox');
    expect(await opened(t, 0)).toMatchObject({
      header: { kind: 'credential.check' },
      body: { kind: 'anthropic_api_key' },
    });
    expect((await opened(t, 1)).body).toEqual({ kind: 'claude_subscription' });
    expect(await opened(t, 2)).toMatchObject({ header: { kind: 'mailbox.check' }, body: {} });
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
      mail: null,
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
      mail: null,
    });
    expect(AUTOMATION_FAILED).toBe('login_automation_failed');
  });

  it('adds the sign-in mail the device read for the person to the link it follows', () => {
    const fallback = ok(1, {
      step: 'authorize',
      url: 'https://claude.ai/x',
      automation: 'failed',
      reason: 'human_check',
    });
    // no watch announced (an older device, or no own mailbox): nothing is promised
    expect(loginProgress(view('delivered', [fallback]), null)).toMatchObject({ step: 'authorize', mail: null });
    const watching = ok(2, { step: 'mail', watching: true });
    expect(loginProgress(view('delivered', [fallback, watching]), null)).toMatchObject({
      step: 'authorize',
      mail: { link: null, code: null, stopped: false },
    });
    // the watch ended without a mail: the person is no longer told that the device reads for them
    const ended = ok(3, { step: 'mail', watching: false });
    expect(loginProgress(view('delivered', [fallback, watching, ended]), null)).toMatchObject({
      step: 'authorize',
      mail: { link: null, code: null, stopped: true },
    });
    const link = ok(3, { step: 'mail', link: 'https://claude.ai/magic-link#abc' });
    expect(loginProgress(view('delivered', [fallback, watching, link]), null)).toEqual({
      step: 'authorize',
      url: 'https://claude.ai/x',
      automationFailed: true,
      reason: 'human_check',
      mail: { link: 'https://claude.ai/magic-link#abc', code: null, stopped: false },
    });
    const code = ok(2, { step: 'mail', code: '123456' });
    expect(loginProgress(view('delivered', [fallback, code]), null)).toMatchObject({
      step: 'authorize',
      mail: { link: null, code: '123456' },
    });
    // the code the person pasted then ends the flow as before
    const done = view('answered', [ok(1, { step: 'done', email: 'tessa@example.com' }, true)], 'r2');
    expect(loginProgress(view('delivered', [fallback, link]), done)).toEqual({
      step: 'done',
      email: 'tessa@example.com',
    });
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

  it('reads waiting, the address with or without a code, done, failures and hub ends', () => {
    const url = 'https://auth.example.com/codex/device';
    expect(programLoginProgress(view('pending', []))).toEqual({ step: 'waiting' });
    const coded = ok(1, { step: 'authorize', url, user_code: 'ABCD-1234' });
    expect(programLoginProgress(view('delivered', [coded]))).toEqual({ step: 'authorize', url, userCode: 'ABCD-1234' });
    const plain = ok(1, { step: 'authorize', url });
    expect(programLoginProgress(view('delivered', [plain]))).toEqual({ step: 'authorize', url, userCode: null });
    expect(programLoginProgress(view('answered', [coded, ok(2, { step: 'done' }, true)]))).toEqual({ step: 'done' });
    const failed = ok(2, { step: 'failed', code: 'login_cli_failed' }, true);
    expect(programLoginProgress(view('answered', [coded, failed]))).toEqual({
      step: 'failed',
      code: 'login_cli_failed',
    });
    // a hub state that ended the request without a final answer wins over a shown address
    expect(programLoginProgress(view('expired', [coded]))).toEqual({ step: 'failed', code: 'timeout' });
    expect(programLoginProgress(view('failed', []))).toEqual({ step: 'failed', code: 'request_failed' });
    // an unverifiable response counts as none
    const forged: OpenedResponse = { seq: 2, status: 'unverifiable', code: 'signature_invalid' };
    expect(programLoginProgress(view('delivered', [plain, forged]))).toMatchObject({ step: 'authorize' });
    expect(programLoginProgress(view('delivered', [forged]))).toEqual({ step: 'waiting' });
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
