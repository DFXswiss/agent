// The sealed mailbox of a deploy target in the browser (ADR-849 sections 3.4 and 3.5, `core/deploy/mailbox.ts`): an
// entry a receiving device's client sealed opens here (fixture `fixtures/deploy/release-mailbox.json`), a
// person's signature entry opens for the device and the reader, every check of the hub and of a reader refuses, and the
// pages of `GET .../entries` and the answer of `POST .../signatures` are read strictly.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import * as hpke from '../../../src/core/crypto/hpke';
import { x25519KeyPair } from '../../../src/core/crypto/keys';
import * as mailbox from '../../../src/core/deploy/mailbox';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { utf8 } from '../../../src/core/encoding/bytes';
import { HubError } from '../../../src/core/net/signedFetch';
import { WEB_DIR } from '../../helpers';
import { codeOf } from '../crypto/helpers';
import { device, failure, header, proposal, releaseText, TARGET } from './world';

const FIXTURE = JSON.parse(readFileSync(join(WEB_DIR, 'tests/fixtures/deploy/release-mailbox.json'), 'utf8'));
const REQUEST = 'a'.repeat(64);
const FP = `SHA256:${'A'.repeat(43)}`;

async function keys() {
  const reader = await x25519KeyPair(new Uint8Array(32).fill(3));
  const dev = await x25519KeyPair(new Uint8Array(32).fill(4));
  return { reader, dev };
}

describe('entries of the device client', () => {
  it('opens the proposal the device sealed and refuses it for another target', async () => {
    const reader = await x25519KeyPair(b64uDecode(FIXTURE.reader_sk));
    const opened = await mailbox.openEntry(FIXTURE.proposal, 'proposal', FIXTURE.target, 'reader', reader);
    expect(opened.body).toEqual({ sig: FIXTURE.sig_sha512, text: FIXTURE.text });
    expect(opened.header.meta).toEqual({ not_after: '2026-12-20T09:00:00Z', request: FIXTURE.request });
    expect(
      await codeOf(() => mailbox.openEntry(FIXTURE.proposal, 'proposal', TARGET.replace('1', '2'), 'reader', reader)),
    ).toBe('header_invalid');
    expect(await codeOf(() => mailbox.openEntry(FIXTURE.proposal, 'status', FIXTURE.target, 'reader', reader))).toBe(
      'header_invalid',
    );
    // another reader key: the box does not open
    const other = await x25519KeyPair(new Uint8Array(32).fill(9));
    expect(await codeOf(() => mailbox.openEntry(FIXTURE.proposal, 'proposal', FIXTURE.target, 'reader', other))).toBe(
      'decrypt_failed',
    );
  });
});

describe('a person signature entry', () => {
  it('opens for the device and the reader, and its info binds the recipient', async () => {
    const { reader, dev } = await keys();
    const one = await device();
    const sig = await one.sign(releaseText());
    const entry = await mailbox.signatureEntry(
      { id: TARGET, deviceKem: dev.publicKey, readerKem: reader.publicKey },
      REQUEST,
      FP,
      sig,
      Date.UTC(2026, 11, 19),
    );
    expect(entry.header.ts).toBe('2026-12-19T00:00:00.000Z');
    expect(Object.keys(entry.boxes).sort()).toEqual(['device', 'reader']);
    for (const [name, key] of [
      ['device', dev],
      ['reader', reader],
    ] as const) {
      const { body } = await mailbox.openEntry(entry, 'signature', TARGET, name, key);
      expect(body).toEqual({ sig, text: null });
    }
    // the device's box does not open as the reader's
    const swapped = { ...entry, boxes: { device: entry.boxes.reader, reader: entry.boxes.device } };
    expect(await codeOf(() => mailbox.openEntry(swapped, 'signature', TARGET, 'reader', reader))).toBe(
      'decrypt_failed',
    );
  });

  it('opens a status for the reader', async () => {
    const { reader } = await keys();
    const one = await device();
    const status = await mailbox.sealEntry(
      header('status', { deployed: '' }),
      { sig: await one.sign('dfx-deploy-status-v1\n'), text: 'dfx-deploy-status-v1\n', v: 1 },
      { reader: reader.publicKey } as never,
    );
    const { body } = await mailbox.openEntry(status, 'status', TARGET, 'reader', reader);
    expect(body.text).toBe('dfx-deploy-status-v1\n');
  });
});

describe('the checks of a header', () => {
  const valid = () => header('proposal', { not_after: '2026-12-20T09:00:00Z', request: REQUEST });

  it.each([
    ['an extra key', { ...valid(), x: 1 }, 'header_invalid'],
    ['another version', { ...valid(), v: 2 }, 'header_invalid'],
    ['another algorithm', { ...valid(), enc_alg: 'X' }, 'header_invalid'],
    ['an id that is no UUIDv7', { ...valid(), id: 'x' }, 'header_invalid'],
    ['a target that is no UUIDv7', { ...valid(), target: 'x' }, 'header_invalid'],
    ['a time without milliseconds', { ...valid(), ts: '2026-12-19T09:00:05Z' }, 'header_invalid'],
    ['a time of no month', { ...valid(), ts: '2026-13-19T09:00:05.000Z' }, 'header_invalid'],
    ['a day that does not exist', { ...valid(), ts: '2026-02-30T09:00:05.000Z' }, 'header_invalid'],
    ['another kind', { ...valid(), kind: 'other' }, 'header_invalid'],
    ['a text outside ASCII', { ...valid(), ts: 'é' }, 'non_ascii'],
    ['a time that is no text', { ...valid(), ts: 5 }, 'header_invalid'],
  ])('refuses %s', async (_name, value, code) => {
    expect(await codeOf(() => mailbox.checkHeader(value))).toBe(code);
  });

  it.each([
    ['proposal', { not_after: '2026-12-20T09:00:00Z' }],
    ['proposal', { not_after: '2026-12-20T09:00:00Z', request: 'A'.repeat(64) }],
    ['proposal', { not_after: '2026-12-20T09:00:00.000Z', request: REQUEST }],
    ['signature', { fingerprint: 'SHA256:x', request: REQUEST }],
    ['signature', { fingerprint: 7, request: REQUEST }],
    ['status', { deployed: 'x' }],
    ['status', { deployed: 7 }],
  ])('refuses the meta %j of a %s', async (kind, meta) => {
    expect(await codeOf(() => mailbox.checkHeader(header(kind as 'proposal', meta as never)))).toBe('header_invalid');
  });

  it('takes the meta of each kind', () => {
    expect(mailbox.checkHeader(header('status', { deployed: REQUEST })).kind).toBe('status');
    expect(mailbox.checkHeader(header('signature', { fingerprint: FP, request: REQUEST })).kind).toBe('signature');
  });
});

describe('the checks of an entry and its body', () => {
  it('refuses another key set, other boxes and a short box', async () => {
    const { reader } = await keys();
    const one = await device();
    const entry = (await proposal(one, reader.publicKey, releaseText())) as mailbox.Entry;
    const refused = (value: unknown) => codeOf(() => mailbox.checkEntry(value, 'proposal', TARGET));
    expect(await refused({ ...entry, x: 1 })).toBe('header_invalid');
    expect(await refused({ ...entry, boxes: [] })).toBe('header_invalid');
    expect(await refused({ ...entry, boxes: { ...entry.boxes, device: entry.boxes.reader } })).toBe('header_invalid');
    expect(await refused({ ...entry, boxes: { reader: b64uEncode(new Uint8Array(47)) } })).toBe('header_invalid');
    expect(await refused({ ...entry, boxes: { reader: '!' } })).toBe('header_invalid');
  });

  it('refuses a body that is no JSON, has other keys, another version, a bad signature or a bad text', async () => {
    const { reader } = await keys();
    const one = await device();
    const head = header('proposal', { not_after: '2026-12-20T09:00:00Z', request: REQUEST });
    const sig = await one.sign('x\n');
    const sealedRaw = async (plain: Uint8Array) => ({
      header: head,
      boxes: { reader: b64uEncode(await hpke.seal(reader.publicKey, mailbox.boxInfo('reader', head), plain)) },
    });
    const opened = async (plain: Uint8Array) =>
      codeOf(async () => mailbox.openEntry(await sealedRaw(plain), 'proposal', TARGET, 'reader', reader));
    const json = (value: unknown) => utf8(JSON.stringify(value));
    expect(await opened(utf8('not json'))).toBe('header_invalid');
    expect(await opened(json({ sig, text: 'x\n' }))).toBe('header_invalid');
    expect(await opened(json({ sig, text: 'x\n', v: 2 }))).toBe('header_invalid');
    expect(await opened(json({ sig: 7, text: 'x\n', v: 1 }))).toBe('header_invalid');
    expect(await opened(json({ sig: 'no armor', text: 'x\n', v: 1 }))).toBe('header_invalid');
    for (const text of ['no final line feed', 'tab\t\n', 'x'.repeat(1024) + '\n', 7]) {
      expect(await opened(json({ sig, text, v: 1 }))).toBe('header_invalid');
    }
    expect(mailbox.isGateText('ok\n', 1024)).toBe(true);
  });

  it('seals nothing the checks refuse', async () => {
    const { reader } = await keys();
    expect(
      await codeOf(() =>
        mailbox.sealEntry(header('proposal', { not_after: '2026-12-20T09:00:00Z', request: REQUEST }), { v: 1 }, {
          reader: reader.publicKey,
        } as never),
      ),
    ).toBe('header_invalid');
  });
});

describe('the pages of GET entries', () => {
  const item = (seq: number) => ({ entry: { seq }, received: '2026-12-19T09:00:05.000Z', seq });

  it('reads every page while more, then stops', async () => {
    const targets: string[] = [];
    const pages = [
      { entries: [item(1), item(2)], more: true, next: 2 },
      { entries: [item(5)], more: false, next: 5 },
    ];
    const client = {
      request: async (_method: string, target: string) => {
        targets.push(target);
        return pages.shift();
      },
    };
    const read = await mailbox.readEntries({ client }, TARGET);
    expect(read.cut).toBe(false);
    expect(read.entries.map((entry) => entry.seq)).toEqual([1, 2, 5]);
    expect(targets).toEqual([
      `/v1/deploy-targets/${TARGET}/entries?after=0&limit=50`,
      `/v1/deploy-targets/${TARGET}/entries?after=2&limit=50`,
    ]);
  });

  it('stops after the most pages one read follows and says so', async () => {
    let seq = 0;
    const client = {
      request: async () => {
        seq += 1;
        return { entries: [item(seq)], more: true, next: seq };
      },
    };
    const read = await mailbox.readEntries({ client }, TARGET);
    expect(read.cut).toBe(true);
    expect(read.entries).toHaveLength(mailbox.MAX_PAGES);
  });

  it('reads from the newest entry back until its caller has enough, and answers in the order of seq', async () => {
    const targets: string[] = [];
    const client = {
      request: async (_method: string, target: string) => {
        targets.push(target);
        const before = Math.min(Number(new URLSearchParams(target.split('?')[1]).get('before')), 8);
        const entries = [item(before - 1), item(before - 2)];
        return { entries, more: before > 3, next: before - 2 };
      },
    };
    const some = await mailbox.readNewest({ client }, TARGET, 10, (read) => read.length >= 4);
    expect(some.cut).toBe(false);
    expect(some.entries.map((entry) => entry.seq)).toEqual([4, 5, 6, 7]);
    expect(targets).toEqual([
      `/v1/deploy-targets/${TARGET}/entries?before=${Number.MAX_SAFE_INTEGER}&limit=10`,
      `/v1/deploy-targets/${TARGET}/entries?before=6&limit=10`,
    ]);
    // never enough: the first entry ends the read
    const all = await mailbox.readNewest({ client: ending(5) }, TARGET, 10, () => false);
    expect(all.entries.map((entry) => entry.seq)).toEqual([1, 2, 3, 4, 5]);
    expect(all.cut).toBe(false);
    // and the most pages one read follows, which says so
    const long = await mailbox.readNewest({ client: ending(1000) }, TARGET, 10, () => false);
    expect(long.entries).toHaveLength(mailbox.MAX_PAGES);
    expect(long.cut).toBe(true);
  });

  /** A mailbox of `last` entries that answers one entry per page, the newest first. */
  const ending = (last: number) => ({
    request: async (_method: string, target: string) => {
      const before = Number(new URLSearchParams(target.split('?')[1]).get('before'));
      const seq = Math.min(before, last + 1) - 1;
      return { entries: [item(seq)], more: seq > 1, next: seq };
    },
  });

  it.each([
    ['a seq not below before', { entries: [item(9)], more: false, next: 9 }],
    ['ascending entries', { entries: [item(3), item(4)], more: false, next: 4 }],
    ['a seq below the first', { entries: [item(0)], more: false, next: 0 }],
  ])('refuses a page read backward with %s', async (_name, answer) => {
    expect(await failure(() => mailbox.pageOf(answer, 9, true))).toBe('unavailable');
  });

  it.each([
    ['no object', []],
    ['other keys', { entries: [], more: false }],
    ['entries that are no list', { entries: {}, more: false, next: 0 }],
    ['more that is no flag', { entries: [], more: 1, next: 0 }],
    ['an item with other keys', { entries: [{ seq: 1 }], more: false, next: 1 }],
    ['a seq not above after', { entries: [item(3), item(3)], more: false, next: 3 }],
    ['a seq that is no integer', { entries: [{ ...item(1), seq: '1' }], more: false, next: 1 }],
    ['a receive time out of form', { entries: [{ ...item(1), received: 'x' }], more: false, next: 1 }],
    ['another next', { entries: [item(1)], more: false, next: 2 }],
  ])('refuses a page with %s', async (_name, answer) => {
    expect(await failure(() => mailbox.pageOf(answer, 0))).toBe('unavailable');
  });
});

describe('POST signatures', () => {
  it('stores one entry and reads its seq strictly', async () => {
    const { reader, dev } = await keys();
    const one = await device();
    const entry = await mailbox.signatureEntry(
      { id: TARGET, deviceKem: dev.publicKey, readerKem: reader.publicKey },
      REQUEST,
      FP,
      await one.sign('x\n'),
      Date.UTC(2026, 11, 19),
    );
    const calls: { target: string; body: unknown }[] = [];
    let answer: unknown = { seq: 7 };
    const client = {
      request: async (_method: string, target: string, options?: { body?: unknown }) => {
        calls.push({ target, body: options?.body });
        return answer;
      },
    };
    expect(await mailbox.postSignature({ client }, entry)).toBe(7);
    expect(calls[0]).toEqual({ target: `/v1/deploy-targets/${TARGET}/signatures`, body: entry });
    for (answer of [null, { seq: 0 }, { seq: '7' }]) {
      const error = await mailbox.postSignature({ client }, entry).catch((caught: unknown) => caught);
      expect(error).toBeInstanceOf(HubError);
    }
  });
});
