// The passkey signature format of deploy approvals (ADR-849 section 1): the shared vector byte for byte with
// `agent_hub.deploy.sshsig`, fresh software-key assertions, and every refusal of `wrapAssertion` and its helpers.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import * as sshsig from '../../../src/core/deploy/sshsig';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { concat, utf8 } from '../../../src/core/encoding/bytes';
import { codeOf } from '../crypto/helpers';
import { WEB_DIR } from '../../helpers';

const VECTOR = JSON.parse(readFileSync(join(WEB_DIR, '..', 'contracts/vectors/deploy/passkey.json'), 'utf8'));
const RP = 'agent.dfx.swiss';
const ORIGIN = 'https://agent.dfx.swiss';
const TEXT = utf8(VECTOR.message);

const vectorApproval = (): sshsig.Approval => ({
  message: TEXT,
  point: b64uDecode(VECTOR.point),
  application: VECTOR.application,
  origin: VECTOR.origin,
});

const vectorAssertion = (): sshsig.Assertion => ({
  authenticatorData: b64uDecode(VECTOR.authenticator_data),
  clientDataJSON: utf8(VECTOR.client_data_json),
  signature: b64uDecode(VECTOR.der_signature),
});

/** A DER INTEGER of a 32-byte big-endian value, minimal, with a leading zero for a set high bit. */
function derInteger(raw: Uint8Array): Uint8Array {
  let at = 0;
  while (at < raw.length - 1 && raw[at] === 0) at++;
  const value = raw[at]! & 0x80 ? concat(new Uint8Array([0]), raw.subarray(at)) : raw.subarray(at);
  return concat(new Uint8Array([0x02, value.length]), value);
}

function der(raw: Uint8Array): Uint8Array {
  const body = concat(derInteger(raw.subarray(0, 32)), derInteger(raw.subarray(32)));
  return concat(new Uint8Array([0x30, body.length]), body);
}

/** A software P-256 authenticator answering WebAuthn `get` ceremonies. */
async function authenticator() {
  const params = { name: 'ECDSA', namedCurve: 'P-256' };
  const pair = (await crypto.subtle.generateKey(params, false, ['sign'])) as CryptoKeyPair;
  const point = new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey));
  let counter = 0;
  const assert = async (
    message: Uint8Array = TEXT,
    flags = 0x05,
    tail = ',"crossOrigin":false}',
  ): Promise<{ assertion: sshsig.Assertion; raw: Uint8Array }> => {
    counter += 1;
    const challenge = await sshsig.signedData(message);
    const clientDataJSON = concat(sshsig.clientDataPrefix(challenge, ORIGIN), utf8(tail));
    const rpHash = new Uint8Array(await crypto.subtle.digest('SHA-256', utf8(RP)));
    const authenticatorData = concat(rpHash, new Uint8Array([flags, 0, 0, 0, counter]));
    const clientHash = new Uint8Array(await crypto.subtle.digest('SHA-256', clientDataJSON));
    const signed = concat(authenticatorData, clientHash);
    const raw = new Uint8Array(await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, pair.privateKey, signed));
    return { assertion: { authenticatorData, clientDataJSON, signature: der(raw) }, raw };
  };
  return { point, assert, approval: { message: TEXT, point, application: RP, origin: ORIGIN } };
}

describe('deploy approval passkey format', () => {
  it('builds the shared vector byte for byte', async () => {
    const approval = vectorApproval();
    expect(await sshsig.wrapAssertion(approval, vectorAssertion())).toBe(VECTOR.armored);
    expect(b64uEncode(await sshsig.signedData(TEXT))).toBe(VECTOR.signed_data);
    expect(sshsig.skKeyLine(approval.point, RP)).toBe(VECTOR.key_line);
    expect(await sshsig.fingerprint(sshsig.skKeyBlob(approval.point, RP))).toBe(VECTOR.fingerprint);
    expect(sshsig.allowedSignersLine(approval.point, RP)).toBe(
      `<principal> namespaces="dfx-deploy-prd" ${VECTOR.key_line}`,
    );
  });

  it('wraps a fresh assertion', async () => {
    const key = await authenticator();
    const { assertion } = await key.assert();
    const armored = await sshsig.wrapAssertion(key.approval, assertion);
    expect(armored.startsWith('-----BEGIN SSH SIGNATURE-----\n')).toBe(true);
  });

  it('wraps an assertion whose r needs a leading zero', async () => {
    const key = await authenticator();
    let found: sshsig.Assertion | null = null;
    for (let attempt = 0; attempt < 128 && found === null; attempt++) {
      const { assertion, raw } = await key.assert();
      if (raw[0]! & 0x80) found = assertion;
    }
    expect(found).not.toBeNull();
    const armored = await sshsig.wrapAssertion(key.approval, found!);
    expect(armored.endsWith('-----END SSH SIGNATURE-----\n')).toBe(true);
  });

  it.each([
    ['no presence', 0x04, ',"crossOrigin":false}'],
    ['no verification', 0x01, ',"crossOrigin":false}'],
    ['attested data', 0x45, ',"crossOrigin":false}'],
    ['extensions', 0x85, ',"crossOrigin":false}'],
    ['cross origin', 0x05, ',"crossOrigin":true}'],
    ['not JSON', 0x05, ',"crossOrigin":'],
  ])('refuses an assertion with %s', async (_name, flags, tail) => {
    const key = await authenticator();
    const { assertion } = await key.assert(TEXT, flags, tail);
    expect(await codeOf(() => sshsig.wrapAssertion(key.approval, assertion))).toBe('header_invalid');
  });

  it('refuses another challenge, another RP, another length and an origin outside the form', async () => {
    const key = await authenticator();
    const other = (await key.assert(utf8('another text\n'))).assertion;
    expect(await codeOf(() => sshsig.wrapAssertion(key.approval, other))).toBe('header_invalid');
    const { assertion } = await key.assert();
    const data = assertion.authenticatorData;
    const foreign = { ...assertion, authenticatorData: concat(new Uint8Array(32), data.subarray(32)) };
    const longer = { ...assertion, authenticatorData: concat(data, new Uint8Array(1)) };
    for (const changed of [foreign, longer]) {
      expect(await codeOf(() => sshsig.wrapAssertion(key.approval, changed))).toBe('header_invalid');
    }
    for (const origin of [`${ORIGIN}"`, `${ORIGIN}ä`]) {
      expect(await codeOf(() => sshsig.wrapAssertion({ ...key.approval, origin }, assertion))).toBe('header_invalid');
    }
  });

  it.each([
    ['not a sequence', '3106020101020101'],
    ['a wrong sequence length', '3007020101020101'],
    ['a truncated integer', '300102'],
    ['no integer tag', '3006030101020101'],
    ['an empty integer', '30050200020101'],
    ['a negative integer', '3006020180020101'],
    ['a non-minimal integer', '300702020001020101'],
    ['a zero scalar', '3006020100020101'],
    ['a scalar above the order', `3026022100${'ff'.repeat(32)}020101`],
    ['trailing bytes', '300702010102010100'],
  ])('refuses a DER signature with %s', async (_name, hex) => {
    const key = await authenticator();
    const { assertion } = await key.assert();
    const signature = Uint8Array.from(hex.match(/../g)!, (pair) => parseInt(pair, 16));
    expect(await codeOf(() => sshsig.wrapAssertion(key.approval, { ...assertion, signature }))).toBe('header_invalid');
  });

  it('refuses an assertion whose P-256 signature does not verify', async () => {
    const key = await authenticator();
    const { assertion } = await key.assert();
    const signature = Uint8Array.from([0x30, 0x06, 0x02, 0x01, 0x01, 0x02, 0x01, 0x01]);
    expect(await codeOf(() => sshsig.wrapAssertion(key.approval, { ...assertion, signature }))).toBe(
      'signature_invalid',
    );
  });

  it.each([
    ['a point that is not uncompressed', new Uint8Array(65), RP],
    ['a short point', concat(new Uint8Array([4]), new Uint8Array(63)), RP],
    ['no application', concat(new Uint8Array([4]), new Uint8Array(64)), ''],
    ['an application outside ASCII', concat(new Uint8Array([4]), new Uint8Array(64)), 'ägent'],
  ])('refuses a key blob with %s', async (_name, point, application) => {
    expect(await codeOf(() => sshsig.skKeyBlob(point, application))).toBe('header_invalid');
  });

  it('verifies the shared vector and a fresh wrapped assertion as the page counts them, by the key inside', async () => {
    expect(await sshsig.verifyApproval(VECTOR.armored, TEXT, VECTOR.origin)).toBe(VECTOR.fingerprint);
    const key = await authenticator();
    const armored = await sshsig.wrapAssertion(key.approval, (await key.assert()).assertion);
    expect(await sshsig.verifyApproval(armored, TEXT, ORIGIN)).toBe(
      await sshsig.fingerprint(sshsig.skKeyBlob(key.point, RP)),
    );
    // another text, another origin
    expect(await codeOf(() => sshsig.verifyWebauthn(armored, utf8('another text\n'), ORIGIN))).toBe(
      'signature_invalid',
    );
    expect(await codeOf(() => sshsig.verifyWebauthn(armored, TEXT, 'https://example.org'))).toBe('signature_invalid');
  });

  it('refuses a signed-data blob without a namespace', async () => {
    expect(await codeOf(() => sshsig.signedData(TEXT, ''))).toBe('header_invalid');
  });
});
