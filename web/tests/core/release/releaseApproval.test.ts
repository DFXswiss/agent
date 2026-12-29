// The one release action's core (ADR-1821 on ADR-849's mailbox, `core/release/releaseApproval.ts`) against the
// simulated routes: the release pull request, the target of agent-core/agent-hub, the newest proposal the device
// signed (and every reason one is not offered), the hub's approval requests in their strict form, and one approval end
// to end - the gesture over exactly the shown text with exactly one key, the signature verified, sealed for the device
// and the reader, and given to the hub.
import { describe, expect, it } from 'vitest';
import { CeremonyCancelled, getAssertion } from '../../../src/core/account/ceremony';
import { freshAssertion } from '../../../src/core/account/proof';
import { prfInput } from '../../../src/core/crypto/kdf';
import { x25519KeyPair } from '../../../src/core/crypto/keys';
import { openEntry } from '../../../src/core/deploy/mailbox';
import {
  allowedSignersLine,
  fingerprint,
  NS_PRD,
  parseSshsig,
  signedData,
  skKeyBlob,
  verifyApproval,
  verifyDeviceSignature,
  wrapAssertion,
} from '../../../src/core/deploy/sshsig';
import type { DeployTarget } from '../../../src/core/deploy/targets';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { bytesOf, utf8 } from '../../../src/core/encoding/bytes';
import { requestOptions } from '../../../src/core/passkey/options';
import type { ApprovalKey } from '../../../src/core/release/approvalKeys';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  againKey,
  approvalOf,
  approvalOptions,
  type ApprovalRequest,
  counted,
  findProposal,
  isReleasePull,
  isReleaseTarget,
  listApprovals,
  loadReleasePull,
  type Proposal,
  RENEWABLE,
  renewable,
  send,
  SendFailed,
  UNDELIVERED,
  sign,
  unusedKeys,
} from '../../../src/core/release/releaseApproval';
import { FakeClient } from '../tasks/world';
import { TargetsHub } from '../deploy/targets-hub';
import {
  approvalAuthenticator,
  device,
  type Device,
  failure,
  header,
  NOW,
  proposal,
  releaseText,
  requestIdOf,
  TARGET,
} from '../deploy/world';

const WG = '0193d5c4-8f00-7000-8000-0000000000a1';
const ME = '0193d5c4-8f00-7000-8000-0000000000a2';
const RP = 'agent.dfx.swiss';
const ORIGIN = 'https://agent.dfx.swiss';

async function targetOf(by: Device, changes: Partial<DeployTarget> = {}): Promise<DeployTarget> {
  const reader = await x25519KeyPair(new Uint8Array(32).fill(8));
  return {
    id: TARGET,
    wg: WG,
    deviceSigLine: by.line,
    deviceKey: by.sig.publicKey,
    deviceKem: by.kem.publicKey,
    readerKem: reader.publicKey,
    ask: [],
    asked: 0,
    version: 1,
    createdBy: ME,
    createdAt: '2026-12-19T09:00:00.000Z',
    retiredAt: null,
    fingerprints: { deviceSig: '', deviceKem: '', reader: '' },
    secret: {
      label: 'Hub',
      repository: 'DFXswiss/agent',
      environment: 'prd',
      branch: 'main',
      target: 'agent-core/agent-hub',
      release: true,
    },
    code: null,
    reader,
    ...changes,
  };
}

async function world() {
  const client = new FakeClient();
  const hub = new TargetsHub(client, WG, ME);
  hub.serve(TARGET);
  const by = await device();
  const target = await targetOf(by);
  const context = { client, now: () => NOW };
  const put = async (text: string, options: Parameters<typeof proposal>[3] = {}) =>
    hub.append(TARGET, await proposal(by, target.readerKem, text, options));
  return { client, hub, by, target, context, put };
}

describe('the release pull request', () => {
  const row = {
    repo: 'DFXswiss/agent',
    number: 2274,
    base: 'main',
    head: 'staging',
    head_sha: 'a'.repeat(40),
    state: 'open',
  };

  it('reads it from the hub and knows the release', async () => {
    const { client, context } = await world();
    client.on('GET /v1/orgs/o/pulls/DFXswiss/agent/2274', () => row);
    const pull = await loadReleasePull(context, 'o', 'DFXswiss/agent', 2274);
    expect(isReleasePull(pull)).toBe(true);
    // a closed or merged release pull request is still the release one (its requests show invalid)
    expect(isReleasePull({ ...pull, state: 'closed' })).toBe(true);
    for (const change of [{ repo: 'DFXswiss/app' }, { base: 'develop' }, { head: 'feature' }]) {
      expect(isReleasePull({ ...pull, ...change })).toBe(false);
    }
  });

  it.each([
    ['no object', null],
    ['another repository', { ...row, repo: 'DFXswiss/app' }],
    ['a repository that is no text', { ...row, repo: 7 }],
    ['another number', { ...row, number: 1 }],
    ['no base', { ...row, base: null }],
    ['no head', { ...row, head: null }],
    ['no head commit', { ...row, head_sha: null }],
    ['no state', { ...row, state: null }],
  ])('refuses an answer with %s', async (_name, answer) => {
    const { client, context } = await world();
    client.on('GET /v1/orgs/o/pulls/DFXswiss/agent/2274', () => answer);
    expect(await failure(() => loadReleasePull(context, 'o', 'DFXswiss/agent', 2274))).toBe('unavailable');
  });

  it('takes only an opened, live target of agent-core/agent-hub', async () => {
    const by = await device();
    const good = await targetOf(by);
    expect(isReleaseTarget(good)).toBe(true);
    const secret = good.secret!;
    for (const other of [
      { retiredAt: '2026-12-19T10:00:00.000Z' },
      { secret: null },
      { secret: { ...secret, release: false } },
    ]) {
      expect(isReleaseTarget(await targetOf(by, other))).toBe(false);
    }
  });
});

describe('the newest proposal', () => {
  it('finds the newest proposal the device signed, skipping entries of other kinds and forged ones', async () => {
    const { hub, target, context, put } = await world();
    await put(releaseText(2274, { nonce: 'f'.repeat(32) }));
    const newest = await put(releaseText());
    hub.append(TARGET, { header: { kind: 'signature' } });
    hub.append(TARGET, { no: 'header' });
    // a proposal the hub could have sealed itself: another key signed it
    const forger = await device('forger');
    await put(releaseText(2274, { nonce: 'e'.repeat(32) }), {
      sig: await forger.sign(releaseText(2274, { nonce: 'e'.repeat(32) })),
    });
    const found = await findProposal(context, target, 2274);
    expect(found.kind).toBe('found');
    const { proposal: chosen } = found as { proposal: Proposal };
    expect(chosen.seq).toBe(newest);
    expect(chosen.request.text).toBe(releaseText());
    await verifyDeviceSignature(chosen.sig, utf8(releaseText()), 'dfx-deploy-proposal', target.deviceKey);
  });

  it('offers none without a proposal, for another pull request or after a proposal of another kind', async () => {
    const { target, context, put } = await world();
    expect(await findProposal(context, target, 2274)).toEqual({ kind: 'none', cut: false });
    await put(releaseText(2275));
    expect(await findProposal(context, target, 2274)).toEqual({ kind: 'none', cut: false });
    const approval =
      'dfx-deploy-approval-v1\nrepository DFXswiss/agent\nenvironment prd\nbranch main\ntarget agent-core/agent-hub\n' +
      `commit ${'2'.repeat(40)}\nbase ${'1'.repeat(40)}\nrollback no\nartifact source\nissued 2026-12-19T09:00:00Z\n` +
      `not-after 2026-12-20T09:00:00Z\nnonce ${'0'.repeat(32)}\n`;
    await put(approval);
    expect(await findProposal(context, target, 2275)).toEqual({ kind: 'none', cut: false });
  });

  it('refuses a newest proposal the gate would refuse and one whose meta differs, and marks an expired one', async () => {
    const { target, context, put } = await world();
    await put(releaseText(2274, { pull: '02274' }));
    expect(await findProposal(context, target, 2274)).toEqual({ kind: 'refused', reason: 'pull' });
    // an expired request stays the newest one, marked: the page shows it invalid and offers no approval
    const late = releaseText(2274, { issued: '2026-12-18T08:00:00Z', 'not-after': '2026-12-19T08:00:00Z' });
    await put(late);
    const expired = (await findProposal(context, target, 2274)) as { kind: string; proposal: Proposal };
    expect([expired.kind, expired.proposal.expired, expired.proposal.request.text]).toEqual(['found', true, late]);
    // a time the gate refuses for its form is no expiry
    await put(releaseText(2274, { issued: '2026-12-19T11:00:00Z', 'not-after': '2026-12-19T12:00:00Z' }));
    expect(await findProposal(context, target, 2274)).toEqual({ kind: 'refused', reason: 'issued_in_future' });
    await put(releaseText());
    const current = (await findProposal(context, target, 2274)) as { proposal: Proposal };
    expect(current.proposal.expired).toBe(false);
    await put(releaseText(), { meta: { request: 'b'.repeat(64) } });
    expect(await findProposal(context, target, 2274)).toEqual({ kind: 'refused', reason: 'meta' });
    await put(releaseText(), { meta: { not_after: '2026-12-20T08:00:00Z' } });
    expect(await findProposal(context, target, 2274)).toEqual({ kind: 'refused', reason: 'meta' });
  });
});

describe('approval requests', () => {
  const request = (changes: Record<string, unknown> = {}) => ({
    request_id: 'c'.repeat(64),
    pull: 2274,
    approvals: [{ fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: ME, at: '2026-12-19T09:10:00.000Z' }],
    count: 1,
    state: 'open',
    merge_request: null,
    ...changes,
  });

  it('reads the requests of the pull request', async () => {
    const { client, hub, context } = await world();
    hub.approvals.push(request(), request({ pull: 7 }));
    const { requests: list, canary } = await listApprovals(context, WG, 2274);
    expect(canary).toBeNull(); // an older hub says nothing of a canary
    expect(list).toHaveLength(1);
    expect(list[0]).toMatchObject({ requestId: 'c'.repeat(64), count: 1, state: 'open', mergeRequest: null });
    expect(client.calls.at(-1)!.target).toBe(
      `/v1/workgroups/${WG}/release-approvals?repo=DFXswiss%2Fagent&number=2274`,
    );
    expect(approvalOf({ ...request(), merge_request: undefined }).mergeRequest).toBeNull();
    // a withdrawn key: open at 1/2 of two stored approvals, with the hub's reason
    const two = request().approvals.concat({ ...request().approvals[0]!, fingerprint: `SHA256:${'B'.repeat(43)}` });
    expect(approvalOf({ ...request(), approvals: two, count: 1, reason: 'key_not_allowlisted' })).toMatchObject({
      count: 1,
      reason: 'key_not_allowlisted',
    });
    expect(approvalOf(request()).reason).toBeNull();
    // an older hub names no act of the person
    expect([approvalOf(request()).ownAct, approvalOf(request({ own_act: true })).ownAct]).toEqual([false, true]);
    client.on(`GET /v1/workgroups/${WG}/release-approvals`, () => ({}));
    expect(await failure(() => listApprovals(context, WG, 2274))).toBe('unavailable');
  });

  it('reads what the hub says of the canary tasks, strictly', async () => {
    const { hub, context } = await world();
    const facts = { model_access: false, created: ['c'.repeat(64)] };
    hub.canary = facts;
    expect((await listApprovals(context, WG, 2274)).canary).toEqual({
      modelAccess: false,
      created: ['c'.repeat(64)],
    });
    for (const wrong of [null, {}, { ...facts, model_access: 'yes' }, { ...facts, created: ['x'] }, { created: [] }]) {
      hub.canary = wrong;
      expect(await failure(() => listApprovals(context, WG, 2274))).toBe('unavailable');
    }
  });

  it.each([
    ['no object', null],
    ['a request ID out of form', request({ request_id: 'x' })],
    ['a pull that is no number', request({ pull: '2274' })],
    ['a pull below one', request({ pull: 0 })],
    ['a GitHub approval out of form', request({ github_approval: { state: 'given', reason: null, at: null } })],
    ['approvals that are no list', request({ approvals: {}, count: 0 })],
    ['an own act that is no flag', request({ own_act: 'merge' })],
    ['a count above the approvals', request({ count: 2 })],
    ['a negative count', request({ count: -1 })],
    ['a reason out of form', request({ reason: 'Not A Code' })],
    ['another state', request({ state: 'merged' })],
    ['a merge request out of form', request({ merge_request: { id: 'x' } })],
    ['an approval that is no object', request({ approvals: [null] })],
    [
      'a fingerprint out of form',
      request({ approvals: [{ fingerprint: 'x', person_id: ME, at: '2026-12-19T09:10:00.000Z' }] }),
    ],
    [
      'a person out of form',
      request({
        approvals: [{ fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: 'x', at: '2026-12-19T09:10:00.000Z' }],
      }),
    ],
    [
      'a time out of form',
      request({ approvals: [{ fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: ME, at: 'x' }] }),
    ],
    ['the same key twice', request({ approvals: [request().approvals[0], request().approvals[0]], count: 2 })],
  ])('refuses a request with %s', async (_name, value) => {
    expect(await failure(() => approvalOf(value))).toBe('unavailable');
  });
});

/** The gesture and the send in one, with the cause of a failed send. */
async function approve(
  context: Parameters<typeof send>[0],
  credentials: Parameters<typeof sign>[1],
  input: Parameters<typeof sign>[2],
): Promise<ApprovalRequest> {
  const signed = await sign(context, credentials, input);
  return send(context, signed).catch((caught: unknown) => {
    throw (caught as SendFailed).failure;
  });
}

describe('one approval', () => {
  async function ready() {
    const made = await world();
    await made.put(releaseText());
    const found = (await findProposal(made.context, made.target, 2274)) as { proposal: Proposal };
    const auth = await approvalAuthenticator(RP, ORIGIN);
    const toKey = async (kind: ApprovalKey['kind'], raw: { id: string; point: string }): Promise<ApprovalKey> => {
      const point = b64uDecode(raw.point);
      return {
        kind,
        credentialId: raw.id,
        createdAt: NOW,
        fingerprint: await fingerprint(skKeyBlob(point, RP)),
        line: allowedSignersLine(point, RP),
        point,
      };
    };
    // a passkey the person signs in with, and a dedicated key: both approve in the same way
    const first = await toKey('sign-in', await auth.add(new Uint8Array([1, 1, 1])));
    const second = await toKey('dedicated', await auth.add(new Uint8Array([2, 2, 2])));
    return { ...made, proposal: found.proposal, auth, first, second };
  }

  it('signs with either kind of key in the same way: the same text, one credential, 37 bytes, no extension', async () => {
    const { context, proposal: shown, auth, first, second } = await ready();
    for (const key of [first, second]) {
      const signed = await sign(context, auth.credentials, { wg: WG, proposal: shown, key, rpId: RP, origin: ORIGIN });
      const asked = auth.state.lastGet!;
      expect(asked.allowCredentials!.map((item) => b64uEncode(item.id as Uint8Array))).toEqual([key.credentialId]);
      expect(asked).toEqual(await approvalOptions(shown.request.text, key, RP));
      expect(asked).not.toHaveProperty('extensions');
      expect(await verifyApproval(signed.signature, utf8(shown.request.text), ORIGIN)).toBe(key.fingerprint);
    }
    // authenticator data with anything after the counter (an extension's output, such as of PRF) is refused
    const credentials = {
      ...auth.credentials,
      get: async (options: Parameters<typeof auth.credentials.get>[0]) => {
        const answer = (await auth.credentials.get(options)) as unknown as { response: Record<string, Uint8Array> };
        const authenticatorData = new Uint8Array([...answer.response.authenticatorData!, 0xa0]);
        return { ...answer, response: { ...answer.response, authenticatorData } };
      },
    } as unknown as typeof auth.credentials;
    const input = { wg: WG, proposal: shown, key: first, rpId: RP, origin: ORIGIN };
    expect(await failure(() => sign(context, credentials, input))).toBe('header_invalid');
  });

  it('keeps a sign-in and an approval with the same passkey apart, in both directions', async () => {
    const { context, proposal: shown, auth, first } = await ready();
    const credential = b64uDecode(first.credentialId);
    const login = {
      rpId: RP,
      allowCredentials: [],
      userVerification: 'required',
      extensions: { prf: { eval: { first: b64uEncode(await prfInput()) } } },
      timeout: 300000,
    };
    const text = utf8(shown.request.text);
    const blob = await signedData(text);
    expect(new TextDecoder().decode(blob.slice(0, 6))).toBe('SSHSIG');
    expect(blob.length).toBeGreaterThan(32);

    // the blob, or 32 bytes that begin like it, as the challenge of a sign-in or a fresh proof: refused before the
    // authenticator is asked
    for (const challenge of [blob, blob.slice(0, 32)]) {
      expect(await failure(() => requestOptions(login, challenge, credential))).toBe('header_invalid');
      const hub = async () => ({
        ceremony_id: '0193002d-0000-7000-8000-000000000042',
        challenge: b64uEncode(challenge),
        options: login,
      });
      expect(await failure(() => freshAssertion(hub, auth.credentials, [first.credentialId]))).toBe('header_invalid');
    }
    expect(auth.state.gestures).toBe(0);

    // the same passkey's answer to a sign-in challenge is no approval of the text
    const answer = await getAssertion(
      auth.credentials,
      await requestOptions(login, new Uint8Array(32).fill(7), credential),
    );
    const wrap = () =>
      wrapAssertion(
        { message: text, point: first.point, application: RP, origin: ORIGIN },
        {
          authenticatorData: bytesOf(answer.response.authenticatorData),
          clientDataJSON: bytesOf(answer.response.clientDataJSON),
          signature: bytesOf(answer.response.signature),
        },
      );
    expect(await failure(wrap)).toBe('header_invalid');

    // and its approval answers a challenge no sign-in and no proof ever has
    await sign(context, auth.credentials, { wg: WG, proposal: shown, key: first, rpId: RP, origin: ORIGIN });
    const signed = new Uint8Array(auth.state.lastGet!.challenge as Uint8Array);
    expect(signed).toEqual(new Uint8Array(blob));
    expect(await failure(() => requestOptions(login, signed, credential))).toBe('header_invalid');
  });

  it('asks for exactly the shown text with exactly one key and gives the hub the signature', async () => {
    const { hub, context, proposal: shown, auth, first, second, target } = await ready();
    const bodies: Record<string, unknown>[] = [];
    hub.approve = (body) => {
      bodies.push(body);
      return {
        request: {
          request_id: shown.request.requestId,
          pull: 2274,
          approvals: [{ fingerprint: first.fingerprint, person_id: ME, at: '2026-12-19T10:00:00.000Z' }],
          count: 1,
          state: 'open',
          merge_request: null,
        },
      };
    };
    const answered = await approve(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
    });
    expect(answered.count).toBe(1);
    // the ceremony: the signed-data blob of the text, one key, user verification, no extension
    const options = auth.state.lastGet!;
    expect(options).toEqual(await approvalOptions(shown.request.text, first, RP));
    expect(new Uint8Array(options.challenge as Uint8Array)).toEqual(await signedData(utf8(shown.request.text)));
    expect(options.allowCredentials).toHaveLength(1);
    expect(options.userVerification).toBe('required');
    expect('extensions' in options).toBe(false);
    // the hub's body, and the signature sealed for the device and the reader
    const body = bodies[0]!;
    expect(body).toMatchObject({
      target: TARGET,
      seq: shown.seq,
      text: shown.request.text,
      proposal_sig: shown.sig,
      credential_id: first.credentialId,
    });
    expect(parseSshsig(body.signature as string).namespace).toBe(NS_PRD);
    const stored = hub.signatures[0]!.body;
    const opened = await openEntry(stored, 'signature', TARGET, 'reader', target.reader!);
    expect(opened.body.sig).toBe(body.signature);
    expect(opened.header.meta).toEqual({ fingerprint: first.fingerprint, request: await requestIdOf(releaseText()) });
    // the keys that have not approved yet
    expect(unusedKeys([first, second], answered)).toEqual([second]);
    expect(unusedKeys([first, second], null)).toEqual([first, second]);
    // an answer of the object itself, for another request
    hub.approve = () => ({ request_id: 'd'.repeat(64), pull: 2274, approvals: [], count: 0, state: 'open' });
    expect(
      await failure(() =>
        approve(context, auth.credentials, { wg: WG, proposal: shown, key: second, rpId: RP, origin: ORIGIN }),
      ),
    ).toBe('unavailable');
  });

  it('refuses another credential and passes a cancelled gesture on', async () => {
    const { context, proposal: shown, auth, first, hub } = await ready();
    auth.state.wrongId = true;
    expect(
      await failure(() =>
        approve(context, auth.credentials, { wg: WG, proposal: shown, key: first, rpId: RP, origin: ORIGIN }),
      ),
    ).toBe('credential_invalid');
    auth.state.wrongId = false;
    auth.state.refuse = 'NotAllowedError';
    const cancelled = await approve(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
    }).catch((caught: unknown) => caught);
    expect(cancelled).toBeInstanceOf(CeremonyCancelled);
    expect(hub.signatures).toHaveLength(0);
    // the header helper's kinds stay in form
    expect(header('status', { deployed: '' }).kind).toBe('status');
    expect(b64uEncode(new Uint8Array([1, 1, 1]))).toBe(first.credentialId);
  });

  const answered = (shown: Proposal, fingerprints: string[]) => ({
    request_id: shown.request.requestId,
    pull: 2274,
    approvals: fingerprints.map((item) => ({ fingerprint: item, person_id: ME, at: '2026-12-19T10:00:00.000Z' })),
    count: fingerprints.length,
    state: 'open',
    merge_request: null,
  });

  it('sends the identical entry again after a lost reply of the mailbox, with no second gesture', async () => {
    const { client, hub, context, proposal: shown, auth, first } = await ready();
    hub.approve = () => answered(shown, [first.fingerprint]);
    const signed = await sign(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
    });
    const gestures = auth.state.lastGet;
    // the hub stores the entry, but its reply is lost
    const route = `POST /v1/deploy-targets/${TARGET}/signatures`;
    const store = client.routes.get(route)!;
    client.on(route, (body, target) => {
      store(body, target);
      throw new HubError('unavailable', 503);
    });
    const lost = (await send(context, signed).catch((caught: unknown) => caught)) as SendFailed;
    expect(lost).toBeInstanceOf(SendFailed);
    expect(lost.signed.stored).toBeNull();
    expect(client.of(`POST /v1/workgroups/${WG}/release-approvals`)).toHaveLength(0);
    // the retry: the same entry with the same ID and bytes, then the hub
    client.on(route, store);
    const request = await send(context, lost.signed);
    expect(counted(lost.signed, request)).toBe(true);
    const sent = client.of(route).map((call) => JSON.stringify(call.body));
    expect(sent).toHaveLength(2);
    expect(sent[1]).toBe(sent[0]);
    expect(auth.state.lastGet).toBe(gestures);
  });

  it('sends the same signature to the hub again after its lost reply, and the entry only once', async () => {
    const { client, hub, context, proposal: shown, auth, first, second } = await ready();
    const signed = await sign(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
    });
    hub.approve = () => {
      throw new HubError('unavailable', 502);
    };
    const lost = (await send(context, signed).catch((caught: unknown) => caught)) as SendFailed;
    // the proposal is entry 1 of the mailbox, the signature entry 2
    expect(lost.signed.stored).toBe(2);
    hub.approve = () => answered(shown, [first.fingerprint]);
    const request = await send(context, lost.signed);
    expect(request.count).toBe(1);
    expect(client.of(`POST /v1/deploy-targets/${TARGET}/signatures`)).toHaveLength(1);
    const bodies = client.of(`POST /v1/workgroups/${WG}/release-approvals`).map((call) => JSON.stringify(call.body));
    expect(bodies).toHaveLength(2);
    expect(bodies[1]).toBe(bodies[0]);
    // whether the hub counted a kept approval
    expect(counted(signed, null)).toBe(false);
    expect(counted(signed, approvalOf(answered(shown, [second.fingerprint])))).toBe(false);
    expect(counted(signed, approvalOf({ ...answered(shown, [first.fingerprint]), request_id: 'e'.repeat(64) }))).toBe(
      false,
    );
  });

  it('hands the sealed GitHub approval in with the approval, sealed anew on every try after the one gesture', async () => {
    const { client, hub, context, proposal: shown, auth, first } = await ready();
    const signed = await sign(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
    });
    const gestures = auth.state.lastGet;
    const sealed: unknown[] = [];
    const seal = async (made: typeof signed) => {
      sealed.push(made.signature);
      return { header: { id: String(sealed.length) } } as never;
    };
    hub.approve = () => {
      throw new HubError('unavailable', 502);
    };
    const lost = (await send(context, signed, seal).catch((caught: unknown) => caught)) as SendFailed;
    const waiting = { state: 'waiting', reason: null, at: null };
    hub.approve = () => ({ ...answered(shown, [first.fingerprint]), github_approval: waiting });
    expect((await send(context, lost.signed, seal)).githubApproval).toEqual(waiting);
    expect(sealed).toEqual([signed.signature, signed.signature]);
    const route = `POST /v1/workgroups/${WG}/release-approvals`;
    const reviews = () => client.of(route).map((call) => (call.body as { review?: unknown }).review);
    expect(reviews()).toEqual([{ header: { id: '1' } }, { header: { id: '2' } }]);
    expect(auth.state.lastGet).toBe(gestures);
    // the device list does not read (or the hub is older): the approval still goes, without it, and the page is told
    let unsealed = 0;
    const failing = () => Promise.reject(new HubError('request_invalid', 400));
    await send(context, signed, failing, () => (unsealed += 1));
    expect('review' in (client.of(route).at(-1)!.body as object)).toBe(false);
    await send(context, signed, failing);
    expect(unsealed).toBe(1);
    // no device can give it: the approval goes without
    await send(context, signed, async () => null);
    expect('review' in (client.of(route).at(-1)!.body as object)).toBe(false);
  });

  it("sends the person's own act in place of an exception and a GitHub approval, and never without it", async () => {
    const { client, hub, context, proposal: shown, auth, first } = await ready();
    const own = { act: 'merge', conditions: ['checks_red'], node_id: null, right: { account_id: 7 } } as const;
    const signed = await sign(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
      own,
    });
    expect(signed.own).toEqual(own);
    const route = `POST /v1/workgroups/${WG}/release-approvals`;
    // no executor takes the merge: nothing goes, and the entry is not posted again
    const lost = (await send(context, signed, () => Promise.reject(new HubError('unavailable', 503))).catch(
      (caught: unknown) => caught,
    )) as SendFailed;
    expect(lost).toBeInstanceOf(SendFailed);
    expect(client.of(route)).toHaveLength(0);
    hub.approve = () => ({ ...answered(shown, [first.fingerprint]), own_act: true });
    const request = await send(context, lost.signed, async () => ({ header: { id: '1' } }) as never);
    expect(request.ownAct).toBe(true);
    const body = client.of(route)[0]!.body as Record<string, unknown>;
    expect(body.act).toEqual({ passed_over: ['checks_red'], request: { header: { id: '1' } }, account_id: 7 });
    expect('review' in body || 'exception' in body).toBe(false);
    // a rollout writes nothing on GitHub
    const rollout = {
      ...signed,
      own: { act: 'rollout', conditions: ['merged_on_github'], node_id: null, right: { account_id: null } },
    } as const;
    await send(context, rollout, async () => null);
    expect((client.of(route)[1]!.body as Record<string, unknown>).act).toEqual({
      passed_over: ['merged_on_github'],
      request: null,
    });
    // a merge the page named no account for leaves the field out
    const unnamed = { ...signed, own: { ...own, right: { account_id: null } } } as const;
    await send(context, unnamed, async () => ({ header: { id: '2' } }) as never);
    expect((client.of(route)[2]!.body as Record<string, unknown>).act).toEqual({
      passed_over: ['checks_red'],
      request: { header: { id: '2' } },
    });
    // an earlier merge of the hub that ended does not count as this rollout
    const merge = (state: string) =>
      ({ ...approvalOf(answered(shown, [first.fingerprint])), mergeRequest: { state, reason: null } }) as never;
    expect(counted(rollout, merge('refused'))).toBe(false);
    expect(counted(rollout, merge('merged'))).toBe(true);
  });

  it('never takes a shortened list of conditions: no gesture, no entry and no order', async () => {
    const { client, context, proposal: shown, auth, first } = await ready();
    const many = Array.from({ length: 12 }, (_, at) => `failed: platform / job-${at}`);
    const whole = { act: 'merge', conditions: many, node_id: null, right: { account_id: 7 } } as const;
    // what the hub answers to `conditions=10`: one named check would cover the two that are not
    const short = { ...whole, conditions: many.slice(0, 10), conditions_total: 12 };
    const input = { wg: WG, proposal: shown, key: first, rpId: RP, origin: ORIGIN };
    expect(await failure(() => sign(context, auth.credentials, { ...input, own: short }))).toBe('unavailable');
    expect(auth.state.gestures).toBe(0);
    const signed = await sign(context, auth.credentials, { ...input, own: { ...whole, conditions_total: 12 } });
    const seal = async () => ({ header: { id: '1' } }) as never;
    const before = client.calls.length;
    const refused = (await send(context, { ...signed, own: short }, seal).catch(
      (caught: unknown) => caught,
    )) as SendFailed;
    expect(refused).toBeInstanceOf(SendFailed);
    expect(refused.failure).toMatchObject({ code: 'unavailable' });
    expect(client.calls).toHaveLength(before);
  });

  it('knows a request that may be approved again, by which key, and that it did not count that approval yet', async () => {
    const { context, proposal: shown, auth, first, second } = await ready();
    const signed = await sign(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
    });
    const at = (state: string, reason: string | null) =>
      ({
        ...approvalOf(answered(shown, [second.fingerprint, first.fingerprint])),
        mergeRequest: { state, reason },
      }) as unknown as ApprovalRequest;
    for (const reason of RENEWABLE) {
      expect(renewable(at('refused', reason))).toBe(true);
      expect(counted(signed, at('refused', reason))).toBe(false);
    }
    for (const other of [at('refused', 'branch_protected'), at('refused', null), at('queued', 'approvals_missing')]) {
      expect(renewable(other)).toBe(false);
      expect(counted(signed, other)).toBe(true);
    }
    expect(renewable(null)).toBe(false);
    expect(renewable(approvalOf(answered(shown, [])))).toBe(false);
    // a key that approved already keeps the count; without one another key approves
    expect(againKey([first, second], approvalOf(answered(shown, [second.fingerprint])))).toBe(second);
    expect(againKey([first, second], approvalOf(answered(shown, [])))).toBe(first);
    expect(againKey([], approvalOf(answered(shown, [])))).toBeNull();
    // the key the person chose goes before both; a chosen one that is not offered any more changes nothing
    const counting = approvalOf(answered(shown, [second.fingerprint]));
    expect(againKey([first, second], counting, first.credentialId)).toBe(first);
    expect(againKey([second], counting, first.credentialId)).toBe(second);
  });

  it('posts the same entry again first after the hub found it undelivered, then the same approval', async () => {
    const { client, hub, context, proposal: shown, auth, first } = await ready();
    const signed = await sign(context, auth.credentials, {
      wg: WG,
      proposal: shown,
      key: first,
      rpId: RP,
      origin: ORIGIN,
    });
    const gestures = auth.state.lastGet;
    hub.approve = () => {
      throw new HubError('conflict', 409, { reason: UNDELIVERED });
    };
    const refused = (await send(context, signed).catch((caught: unknown) => caught)) as SendFailed;
    // the mailbox answered, but the hub does not find the entry: the next send posts it again
    expect(refused.signed.stored).toBeNull();
    hub.approve = () => answered(shown, [first.fingerprint]);
    const request = await send(context, refused.signed);
    expect(counted(refused.signed, request)).toBe(true);
    const entries = client.of(`POST /v1/deploy-targets/${TARGET}/signatures`).map((call) => JSON.stringify(call.body));
    expect(entries).toHaveLength(2);
    expect(entries[1]).toBe(entries[0]);
    const bodies = client.of(`POST /v1/workgroups/${WG}/release-approvals`).map((call) => JSON.stringify(call.body));
    expect(bodies).toHaveLength(2);
    expect(bodies[1]).toBe(bodies[0]);
    expect(auth.state.lastGet).toBe(gestures);
    // another refusal keeps what the mailbox took
    hub.approve = () => {
      throw new HubError('conflict', 409, { reason: 'key_used' });
    };
    const other = (await send(context, refused.signed).catch((caught: unknown) => caught)) as SendFailed;
    expect(other.signed.stored).not.toBeNull();
  });
});
