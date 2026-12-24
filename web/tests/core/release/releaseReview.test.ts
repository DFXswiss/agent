// The GitHub approval that goes with a release approval (ADR-1821 section 7, `core/release/releaseReview.ts`): the
// bodies against their contracts, the request sealed to the central executor the hub prefers whose keys the verified log
// confirms - and to nobody else -, the envelope handed in with the approval only, and the strict answer.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { openRequest } from '../../../src/core/crypto/request';
import type { Envelope } from '../../../src/core/crypto/request';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { setLog } from '../../../src/core/store/slices/orgs';
import de from '../../../src/core/i18n/lazy/merge.de.json';
import en from '../../../src/core/i18n/lazy/merge.en.json';
import { REASONS } from '../../../src/core/merges/model';
import { checkResponseBody, validRequestBody } from '../../../src/core/requests/bodies';
import { type Signed } from '../../../src/core/release/releaseApproval';
import { githubApprovalOf, RELEASE_REVIEW, REVIEW_OUTCOMES, sealReview } from '../../../src/core/release/releaseReview';
import { WEB_DIR } from '../../helpers';
import { actor } from '../log/world';
import { taskWorld } from '../tasks/world';

const contract = (name: string) =>
  JSON.parse(readFileSync(join(WEB_DIR, '..', 'contracts', name), 'utf8')) as {
    $defs: Record<string, { enum: string[] }>;
  };
const POINT = new Uint8Array(65).fill(4);
const signedOf = (wg: string) =>
  ({
    wg,
    proposal: { request: { text: 'dfx-agent-release-v1\n' } },
    key: { point: POINT },
    signature: '-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----\n',
  }) as unknown as Signed;

/** A device of the verified log that is a central executor. */
async function withExecutor(features: string[] = ['github.release_review']) {
  const t = await taskWorld();
  const device = await actor('dev-central');
  await t.world.admitDevice(t.me, device, [t.wg]);
  setLog(t.store, t.org, t.world.log!);
  const row = (id: string, more: Record<string, unknown> = {}) => ({
    device_id: id,
    kind: 'platform',
    org_id: t.org,
    wg_ids: [t.wg],
    online: true,
    last_seen_at: null,
    features,
    ...more,
  });
  t.client.on('GET /v1/me/devices', () => ({ devices: [row(device.id)], central: [device.id] }));
  return { ...t, device, row };
}

describe('the bodies of github.release_review', () => {
  const body = { text: 'a\n', signature: 'b', key: 'A'.repeat(87) };

  it('takes exactly the request of the contract', () => {
    expect(validRequestBody(RELEASE_REVIEW, body, false)).toBe(true);
    for (const bad of [
      {},
      { ...body, more: 1 },
      { ...body, text: '' },
      { ...body, text: 'x'.repeat(1025) },
      { ...body, signature: 7 },
      { ...body, key: 'A'.repeat(86) },
    ]) {
      expect(validRequestBody(RELEASE_REVIEW, bad as never, false)).toBe(false);
    }
    expect(validRequestBody(RELEASE_REVIEW, body, true)).toBe(false);
  });

  it('takes every outcome of the contract and nothing else', () => {
    expect([...REVIEW_OUTCOMES]).toEqual(contract('common.json').$defs.release_review_outcome!.enum);
    const accepts = (value: unknown) => checkResponseBody(RELEASE_REVIEW, value) !== null;
    for (const outcome of REVIEW_OUTCOMES) expect(accepts({ step: 'done', outcome })).toBe(true);
    expect(accepts({ step: 'done', outcome: 'given', login: 'octo-user' })).toBe(true);
    expect(accepts({ step: 'done', outcome: 'approved' })).toBe(false);
    expect(accepts({ step: 'progress', outcome: 'given' })).toBe(false);
    expect(accepts({ step: 'done', outcome: 'given', login: '../x' })).toBe(false);
  });

  it('has words in both languages for every reason of the merge list', () => {
    const failures = [...REVIEW_OUTCOMES.slice(1), 'review_unanswered', 'github_approval_pending'];
    for (const reason of failures) {
      expect(REASONS as readonly string[]).toContain(reason);
      for (const words of [de, en] as Record<string, string>[]) expect(words[`reason.${reason}`]).toBeTruthy();
    }
  });
});

describe('sealReview', () => {
  it('seals the text, the signature and the key to the central executor the hub prefers', async () => {
    const t = await withExecutor();
    const envelope = (await sealReview(t.context, signedOf(t.wg))) as Envelope;
    expect(envelope.header).toMatchObject({ kind: RELEASE_REVIEW, user: t.me.id, device: t.device.id, follows: '' });
    const plain = await openRequest(t.device.identity.kem, envelope, t.me.identity.sigPublic());
    expect(JSON.parse(fromUtf8(plain))).toEqual({
      text: 'dfx-agent-release-v1\n',
      signature: signedOf(t.wg).signature,
      key: b64uEncode(POINT),
    });
    expect(t.client.calls.map((call) => `${call.method} ${call.target}`)).toEqual([
      `GET /v1/me/devices?purpose=release_review&wg=${t.wg}`,
    ]);
  });

  it('seals to nobody without an online executor that takes the request', async () => {
    const t = await withExecutor();
    const sealed = () => sealReview(t.context, signedOf(t.wg));
    // the same device, online and able, is no central executor
    t.client.on('GET /v1/me/devices', () => ({ devices: [t.row(t.device.id)] }));
    expect(await sealed()).toBeNull();
    const central = [t.device.id];
    t.client.on('GET /v1/me/devices', () => ({ devices: [t.row(t.device.id, { online: false })], central }));
    expect(await sealed()).toBeNull();
    const older = await withExecutor(['github.ways']);
    expect(await sealReview(older.context, signedOf(older.wg))).toBeNull();
  });

  it('takes no other device the hub lists in the place of the preferred one', async () => {
    const t = await withExecutor();
    const listed = t.row(t.device.id, { can: ['release_review'] });
    const unknown = '00000000-0000-7000-8000-000000000001';
    const sealed = (devices: unknown[], preferred: string | null) => {
      t.client.request = () => Promise.resolve({ devices, preferred }); // the answer as given
      return sealReview(t.context, signedOf(t.wg));
    };
    expect((await sealed([listed], t.device.id))!.header.device).toBe(t.device.id);
    expect(await sealed([listed], null)).toBeNull();
    // the preferred executor's keys are not in the verified log
    expect(await sealed([t.row(unknown, { can: ['release_review'] }), listed], unknown)).toBeNull();
  });
});

describe('githubApprovalOf', () => {
  const at = '2026-12-24T10:00:00.000Z';

  it('reads the three states and none', () => {
    for (const value of [
      { state: 'waiting', reason: null, at: null },
      { state: 'given', reason: null, at },
      { state: 'refused', reason: 'review_no_access', at },
      { state: 'refused', reason: 'review_unanswered', at: null },
    ]) {
      expect(githubApprovalOf(value)).toEqual(value);
    }
    expect(githubApprovalOf(null)).toBeNull();
    expect(githubApprovalOf(undefined)).toBeNull(); // a hub before this answer
  });

  it.each([
    ['no object', 'given'],
    ['another state', { state: 'approved', reason: null, at }],
    ['a given one without its time', { state: 'given', reason: null, at: null }],
    ['a given one with a reason', { state: 'given', reason: 'review_no_access', at }],
    ['a refused one without a reason', { state: 'refused', reason: null, at }],
    ['a time out of form', { state: 'given', reason: null, at: 'now' }],
  ])('refuses %s', (_name, value) => {
    expect(githubApprovalOf(value)).toBeUndefined();
  });
});
