// The address of a subscription sealed for the members of one organization (04-crypto.md section 4.4d): the browser
// opens what `agent_hub.crypto.subaddress` sealed (the value below is its output with the key bytes 0..31 and a zero
// nonce), seals the same text, and refuses every other binding and every text out of form. The same for the owner of the
// record, whose credential key seals it (ADR-1892 section 6e): neither text opens as the other.
import { describe, expect, it } from 'vitest';
import * as aead from '../../../src/core/crypto/aead';
import { Secret } from '../../../src/core/crypto/secret';
import * as sa from '../../../src/core/crypto/subaddress';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { concat, utf8 } from '../../../src/core/encoding/bytes';
import { codeOf } from './helpers';

const ORG = '01930001-0000-7000-8000-000000000001';
const RECORD = '01930071-0000-7000-8000-000000000071';
const BINDING = { orgId: ORG, epoch: 2, recordId: RECORD };
const VECTOR =
  'AAAAAAAAAAAAAAAAgBhWPkTVe-MmYWjl6jJNpDF99iDGhZRim-n5ZSVHlceGdJKxyTeQOlP-gf4iLE0I_vb-F_rZ2r5kYLgRhmxA' +
  'B-nv3wR28WFTxwWuJHZa2OKRGaIYC2YoKIyhif7y1_0AZ5TpBBXaEzpC9ML39cHhDwz2-Oya2vwX4Xkh5qqt3XBO2F_UhNKOEYeU' +
  'IGxhM0o8yvUKf8csbnIhD9hKTY79bMWJt6zh4B7gwvOthn8VL7857MXY3uQ7kdJC3C7vgOrFfUUKy4vLmRK94KQzXSiSvQoLJFp-' +
  'Rd1TBsGl_8o6FHjmDzgxctwaT-yXy0JJrlJ4zjB-6Rolu5Vd5yNz2vgvGlJDmgbgU4ntu17nyJCH-VjMGHvYfWr_rGQTbbU53OrB' +
  'Pfy9RbrEavn6p9LmkzH1ho2GEWYqApB0MVw5XXK24ZVEVcntRIJxERhjmFCIg8DQ0WUnAazdXvmuEBw5khddn12Fx-oEklUO';
const OWNER = '01930002-0000-7000-8000-000000000005';
const OWNED = { ownerId: OWNER, epoch: 2, recordId: RECORD };
/** The owner's form of the same address under the same key and nonce, the same text in the hub's and runner's test. */
const OWNER_VECTOR =
  'AAAAAAAAAAAAAAAARafhoNfrFV7RrIJcj-GVeYkNCQ4RNkBnXD5iZ0_MR3Ek4K41X387dLRVcIdnk2gT8BwWleRRsx6R6rj0O6vt' +
  'puwDOiSzomKdg147SzAWbvZvSbq5ue71M-v8vAk4petNvc3t0I0Yn36sKesGbQMLT_s9mrJ92rGqEhaAlgQxi1KsvJLUQKC36GBz' +
  'Mucgg3kTYoJPNifI7rL4vWO-5C1BTUTDM4FyLhhp6RK6OlgHfX8xo1xXTkFtZVl_qL1U0ydFoUcVSxOEUbznD_9KabvmI1MUdQBQ' +
  'tT6C5wyv5Gl6kOitn6Is1uREnxt8ihXxdbBUGmH9-HB5eG7UpvjWjd8VnapPCLt2zNws9KZvN_OrQS-zAJfwBw2-oGvmJucHCwwY' +
  'v_sE8MUY31kSGVGYnRLjt8aXjujaUuCfmJ_8BuhSJPRdbAyv7KqgRhJzxRsFYBlOXJpvFqI3xXty9_H6-JDHS8QJv87OzTbt';

const key = () => Secret.of(Uint8Array.from({ length: 32 }, (_, index) => index));
const other = () => Secret.of(Uint8Array.from({ length: 32 }, (_, index) => index + 1));

describe('subscription address', () => {
  it('opens the hub reference and seals the same text', async () => {
    expect(VECTOR.length).toBe(sa.SEALED_CHARS);
    expect(await sa.openAddress(key(), BINDING, VECTOR)).toBe('team@example.com');
    expect(await sa.sealAddress(key(), BINDING, 'team@example.com', new Uint8Array(12))).toBe(VECTOR);
  });

  it('gives every address one length', async () => {
    for (const email of [
      'a@example.com',
      `${'x'.repeat(64)}@${'d'.repeat(63)}.example.com`,
      `${'"'.repeat(64)}@example.com`,
    ]) {
      const sealed = await sa.sealAddress(key(), BINDING, email);
      expect(sealed.length).toBe(sa.SEALED_CHARS);
      expect(await sa.openAddress(key(), BINDING, sealed)).toBe(email);
    }
  });

  it('opens nowhere else', async () => {
    const elsewhere = [
      { orgId: '01930001-0000-7000-8000-000000000002', epoch: 2, recordId: RECORD },
      { orgId: ORG, epoch: 3, recordId: RECORD },
      { orgId: ORG, epoch: 2, recordId: '01930071-0000-7000-8000-000000000072' },
    ];
    for (const binding of elsewhere) {
      expect(await codeOf(() => sa.openAddress(key(), binding, VECTOR))).toBe('decrypt_failed');
    }
    expect(await codeOf(() => sa.openAddress(other(), BINDING, VECTOR))).toBe('decrypt_failed');
  });

  it('refuses an organization key that is not 32 bytes before it derives anything', async () => {
    for (const length of [16, 31, 33, 64]) {
      const wrong = () => Secret.of(new Uint8Array(length));
      expect(await codeOf(() => sa.addressKey(wrong()))).toBe('header_invalid');
      expect(await codeOf(() => sa.sealAddress(wrong(), BINDING, 'team@example.com'))).toBe('header_invalid');
      expect(await codeOf(() => sa.openAddress(wrong(), BINDING, VECTOR))).toBe('header_invalid');
    }
  });

  it('refuses a text out of form', async () => {
    expect(await codeOf(() => sa.openAddress(key(), BINDING, VECTOR.slice(1)))).toBe('header_invalid');
    expect(await codeOf(() => sa.sealAddress(key(), BINDING, 'no-at'))).toBe('header_invalid');
    expect(await codeOf(() => sa.sealAddress(key(), { ...BINDING, epoch: 0 }, 'a@example.com'))).toBe('header_invalid');
    const aadKey = await sa.addressKey(key());
    for (const text of ['{"email":"a@example.com","x":1}', '{ "email":"a@example.com"}', '{"email":"no-at"}']) {
      const raw = utf8(text);
      const padded = concat(raw, new Uint8Array(sa.PLAIN_BYTES - raw.length));
      const sealed = b64uEncode(await aead.sealBlob(aadKey, padded, sa.addressAad(ORG, 2, RECORD)));
      expect(await codeOf(() => sa.openAddress(key(), BINDING, sealed))).toBe('header_invalid');
    }
  });
});

describe('subscription address of the owner', () => {
  it('opens the hub reference and seals the same text', async () => {
    expect(OWNER_VECTOR.length).toBe(sa.SEALED_CHARS);
    expect(await sa.openOwnerAddress(key(), OWNED, OWNER_VECTOR)).toBe('team@example.com');
    expect(await sa.sealOwnerAddress(key(), OWNED, 'team@example.com', new Uint8Array(12))).toBe(OWNER_VECTOR);
    const fresh = await sa.sealOwnerAddress(key(), OWNED, 'team@example.com');
    expect(fresh).not.toBe(OWNER_VECTOR);
    expect(await sa.openOwnerAddress(key(), OWNED, fresh)).toBe('team@example.com');
  });

  it('opens nowhere else, and never as the address of an organization', async () => {
    const elsewhere = [
      { ...OWNED, ownerId: RECORD },
      { ...OWNED, epoch: 3 },
      { ...OWNED, recordId: '01930071-0000-7000-8000-000000000072' },
    ];
    for (const binding of elsewhere) {
      expect(await codeOf(() => sa.openOwnerAddress(key(), binding, OWNER_VECTOR))).toBe('decrypt_failed');
    }
    expect(await codeOf(() => sa.openOwnerAddress(other(), OWNED, OWNER_VECTOR))).toBe('decrypt_failed');
    // the same key, ID, epoch and record: the label alone keeps the two apart
    expect(await codeOf(() => sa.openOwnerAddress(key(), { ...OWNED, ownerId: ORG }, VECTOR))).toBe('decrypt_failed');
    const asMembers = { ...BINDING, orgId: OWNER };
    expect(await codeOf(() => sa.openAddress(key(), asMembers, OWNER_VECTOR))).toBe('decrypt_failed');
  });

  it('refuses a wrong key length and a text out of form', async () => {
    const short = () => Secret.of(new Uint8Array(31));
    expect(await codeOf(() => sa.ownerAddressKey(short()))).toBe('header_invalid');
    expect(await codeOf(() => sa.openOwnerAddress(key(), OWNED, OWNER_VECTOR.slice(1)))).toBe('header_invalid');
    expect(await codeOf(() => sa.sealOwnerAddress(key(), OWNED, 'no-at'))).toBe('header_invalid');
    expect(await codeOf(() => sa.sealOwnerAddress(key(), { ...OWNED, epoch: 0 }, 'a@example.com'))).toBe(
      'header_invalid',
    );
    const raw = utf8('{"email":"no-at"}');
    const padded = concat(raw, new Uint8Array(sa.PLAIN_BYTES - raw.length));
    const ownerKey = await sa.ownerAddressKey(key());
    const sealed = b64uEncode(await aead.sealBlob(ownerKey, padded, sa.ownerAddressAad(OWNER, 2, RECORD)));
    expect(await codeOf(() => sa.openOwnerAddress(key(), OWNED, sealed))).toBe('header_invalid');
  });
});
