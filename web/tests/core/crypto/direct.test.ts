// U-WEB-crypto-direct (ADR-1050 C2): the format of a direct message - the key per message and its wrap per reader,
// the header, the body, sealing, verifying and opening, and every refusal in the order of the contract.
import { beforeAll, describe, expect, it } from 'vitest';
import * as D from '../../../src/core/crypto/direct';
import { CryptoError } from '../../../src/core/crypto/errors';
import { Secret } from '../../../src/core/crypto/secret';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { type Actor, actors, idOf, TS } from '../log/world';

const code = async (run: () => unknown): Promise<string | null> => {
  try {
    await run();
  } catch (error) {
    if (error instanceof CryptoError) return error.code;
    throw error;
  }
  return null;
};

let ada: Actor, bob: Actor, eve: Actor;
let id: string, org: string;
const key = () => Secret.of(new Uint8Array(32).fill(9));

beforeAll(async () => {
  [ada, bob, eve] = await actors('ada', 'bob', 'eve');
  id = await idOf('message');
  org = await idOf('org');
});

const readerOf = (actor: Actor): D.Reader => ({ id: actor.id, kem: actor.identity.public().kem });
const input = (patch: Partial<D.HeaderInput> = {}): D.HeaderInput => ({
  id,
  org,
  author: ada.id,
  to: bob.id,
  reply_to: '',
  ts: TS,
  ...patch,
});
const seal = (text = 'hello Bob', patch: Partial<D.HeaderInput> = {}) =>
  D.sealMessage(input(patch), [readerOf(ada), readerOf(bob)], text, ada.identity.sig.privateKey);

describe('the message key and its wraps', () => {
  it('derives the content key only from a 32-byte key and a 32-byte salt', async () => {
    await expect(D.messageKey(key(), new Uint8Array(32))).resolves.toBeDefined();
    expect(await code(() => D.messageKey(Secret.of(new Uint8Array(31)), new Uint8Array(32)))).toBe('header_invalid');
    expect(await code(() => D.messageKey(key(), new Uint8Array(31)))).toBe('header_invalid');
  });

  it('binds a wrap to the message, the org and the reader, and opens it only for that reader', async () => {
    const wrap = await D.wrapMessageKey(b64uDecode(bob.identity.public().kem), id, org, bob.id, key());
    expect(b64uDecode(wrap)).toHaveLength(D.WRAP_BYTES);
    const opened = await D.unwrapMessageKey(bob.identity.kem, id, org, bob.id, wrap);
    expect(opened.reveal((raw) => [...raw])).toEqual([...new Uint8Array(32).fill(9)]);
    expect(await code(() => D.unwrapMessageKey(bob.identity.kem, id, org, ada.id, wrap))).toBe('decrypt_failed');
    expect(await code(() => D.unwrapMessageKey(eve.identity.kem, id, org, bob.id, wrap))).toBe('decrypt_failed');
    expect(
      await code(() => D.unwrapMessageKey(bob.identity.kem, id, org, bob.id, b64uEncode(new Uint8Array(79)))),
    ).toBe('header_invalid');
    expect(await code(() => D.wrapMessageKey(new Uint8Array(32), id, org, bob.id, Secret.of(new Uint8Array(16))))).toBe(
      'header_invalid',
    );
  });

  it('builds the info of a wrap from UUIDs only', async () => {
    expect(new TextDecoder().decode(D.keyInfo(id, org, bob.id))).toBe(
      `agent.dfx.swiss/v1/dm-key\0{"id":"${id}","org":"${org}","recipient":"${bob.id}"}`,
    );
    expect(await code(() => D.keyInfo('x', org, bob.id))).toBe('header_invalid');
  });
});

describe('the header and the body', () => {
  it('accepts a sealed header and refuses every other form of the readers', async () => {
    const { header } = await seal();
    expect(D.checkHeader(header)).toBe(header);
    const keys = header.keys as Record<string, string>;
    const wrap = keys[ada.id]!;
    const many = Object.fromEntries(
      await Promise.all(Array.from({ length: 65 }, async (_, n) => [await idOf(`reader ${n}`), wrap])),
    );
    for (const bad of [
      null,
      [wrap, wrap],
      { [ada.id]: wrap },
      many,
      { [ada.id]: wrap, reader: wrap },
      { [ada.id]: wrap, [bob.id]: b64uEncode(new Uint8Array(79)) },
    ]) {
      expect(await code(() => D.checkHeader({ ...header, keys: bad }))).toBe('header_invalid');
    }
    expect(D.checkHeader({ ...header, keys: Object.fromEntries(Object.entries(many).slice(0, 64)) })).toBeDefined();
  });

  it('refuses a wrong version, algorithm, ID, reply, time, salt or nonce, and accepts a reply', async () => {
    const { header } = await seal('a reply', { reply_to: id });
    expect(D.checkHeader(header).reply_to).toBe(id);
    for (const patch of [
      { v: 2 },
      { alg: 'A128GCM' },
      { id: 'x' },
      { org: 'x' },
      { author: 'x' },
      { to: 'x' },
      { reply_to: 'x' },
      { ts: 'yesterday' },
      { salt: 'AAAA' },
      { nonce: 'AAAA' },
    ]) {
      expect(await code(() => D.checkHeader({ ...header, ...patch }))).toBe('header_invalid');
    }
    const { v: _v, ...short } = header;
    expect(await code(() => D.checkHeader(short))).toBe('header_invalid');
  });

  it('checks the body: exact keys, version 1 and the community text rule', async () => {
    expect(D.checkBody({ text: 'hi', v: 1 })).toEqual({ text: 'hi', v: 1 });
    expect(new TextDecoder().decode(D.bodyBytes('Grüezi'))).toBe('{"text":"Grüezi","v":1}');
    for (const bad of [{ text: 'hi' }, { text: 'hi', v: 2 }, { text: ' hi', v: 1 }, { text: '', v: 1 }, 'hi']) {
      expect(await code(() => D.checkBody(bad))).toBe('header_invalid');
    }
  });
});

describe('sealing, verifying and opening', () => {
  it('seals for every reader: each opens the same text, a principal without a wrap opens nothing', async () => {
    const message = await seal('Hallo Bob\nzweite Zeile');
    const sig = b64uDecode(ada.identity.public().sig);
    expect(Object.keys(message.header.keys as object).sort()).toEqual([ada.id, bob.id].sort());
    expect(await D.openMessage(message, sig, bob.id, bob.identity.kem)).toEqual({
      text: 'Hallo Bob\nzweite Zeile',
      v: 1,
    });
    expect((await D.openMessage(message, sig, ada.id, ada.identity.kem)).text).toBe('Hallo Bob\nzweite Zeile');
    expect(await code(() => D.openMessage(message, sig, eve.id, eve.identity.kem))).toBe('decrypt_failed');
    // the wrap of bob opened with another key
    expect(await code(() => D.openMessage(message, sig, bob.id, eve.identity.kem))).toBe('decrypt_failed');
    expect(await D.verifyMessage(message, sig)).toEqual(message.header);
  });

  it('refuses a message signed by someone else, a changed reader set and a body that breaks the text rule', async () => {
    const message = await seal();
    const evil = b64uDecode(eve.identity.public().sig);
    expect(await code(() => D.verifyMessage(message, evil))).toBe('signature_invalid');
    const keys = { ...(message.header.keys as Record<string, string>) };
    delete keys[ada.id];
    keys[eve.id] = (message.header.keys as Record<string, string>)[ada.id]!;
    const sig = b64uDecode(ada.identity.public().sig);
    expect(await code(() => D.verifyMessage({ ...message, header: { ...message.header, keys } }, sig))).toBe(
      'signature_invalid',
    );
    expect(await code(() => seal(' padded'))).toBe('header_invalid');
  });

  it('is deterministic with fixed key, ephemeral keys, salt and nonce (the vectors), and fresh otherwise', async () => {
    const fixed = {
      key: key(),
      ephemeral: [new Uint8Array(32).fill(1), new Uint8Array(32).fill(2)],
      saltNonce: [new Uint8Array(32).fill(3), new Uint8Array(12).fill(4)] as const,
    };
    const readers = [readerOf(ada), readerOf(bob)];
    const one = await D.sealMessage(input(), readers, 'same', ada.identity.sig.privateKey, fixed);
    const two = await D.sealMessage(input(), readers, 'same', ada.identity.sig.privateKey, fixed);
    expect(two).toEqual(one);
    const fresh = await seal('same');
    expect(fresh.ct).not.toBe(one.ct);
    expect(fresh.header.salt).not.toBe(one.header.salt);
  });
});
