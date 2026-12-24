// The open deploy request of a target from the clear headers of its mailbox (`core/deploy/openRequest.ts`): the newest
// proposal that has not expired and that no later status names deployed; `cut` when the read was cut; entries without
// the hub's header form are skipped; the address of the approval page.
import { describe, expect, it } from 'vitest';
import type { Listed } from '../../../src/core/deploy/mailbox';
import { approvalPath, loadOpenRequest, type OpenState, openRequestOf } from '../../../src/core/deploy/openRequest';
import { uuid7 } from '../../../src/core/encoding/ids';

const TARGET = uuid7(Date.UTC(2026, 11, 23));
const NOW = Date.parse('2026-12-23T12:00:00Z');
const A = 'a'.repeat(64);
const B = 'b'.repeat(64);
const NONE: OpenState = { kind: 'none' };

function entry(seq: number, kind: string, meta: Record<string, string>): Listed {
  return {
    seq,
    received: '2026-12-23T11:00:00.000Z',
    entry: {
      header: {
        v: 1,
        id: uuid7(Date.UTC(2026, 11, 23) + seq),
        target: TARGET,
        kind,
        ts: '2026-12-23T11:00:00.000Z',
        meta,
        enc_alg: 'HPKE-X25519-A256GCM',
      },
      boxes: {},
    },
  };
}

const proposal = (seq: number, request: string, notAfter = '2026-12-24T11:00:00Z') =>
  entry(seq, 'proposal', { not_after: notAfter, request });
const status = (seq: number, deployed: string) => entry(seq, 'status', { deployed });
/** The request ID of an open state, or its kind. */
const what = (state: OpenState): string => (state.kind === 'open' ? state.request : state.kind);

describe('the open deploy request of a target', () => {
  it('is the newest proposal that has not expired', () => {
    expect(openRequestOf([], false, NOW)).toEqual(NONE);
    expect(openRequestOf([proposal(1, A)], false, NOW)).toEqual({
      kind: 'open',
      request: A,
      notAfter: '2026-12-24T11:00:00Z',
      seq: 1,
    });
    expect(what(openRequestOf([proposal(1, A), proposal(2, B)], false, NOW))).toBe(B);
    // expired, also exactly at its not-after
    expect(openRequestOf([proposal(1, A, '2026-12-23T11:59:59Z')], false, NOW)).toEqual(NONE);
    expect(openRequestOf([proposal(1, A, '2026-12-23T12:00:00Z')], false, NOW)).toEqual(NONE);
    // a newer expired proposal replaces an older valid one
    expect(openRequestOf([proposal(1, A), proposal(2, B, '2026-12-23T11:00:00Z')], false, NOW)).toEqual(NONE);
  });

  it('is closed by a later status that names it deployed, not by another or an earlier one', () => {
    expect(openRequestOf([proposal(1, A), status(2, A)], false, NOW)).toEqual(NONE);
    expect(what(openRequestOf([proposal(1, A), status(2, B)], false, NOW))).toBe(A);
    expect(what(openRequestOf([proposal(1, A), status(2, '')], false, NOW))).toBe(A);
    expect(what(openRequestOf([status(1, A), proposal(2, A)], false, NOW))).toBe(A);
    // the newest status decides
    expect(what(openRequestOf([proposal(1, A), status(2, A), status(3, '')], false, NOW))).toBe(A);
    expect(openRequestOf([proposal(1, A), status(3, A), status(2, '')], false, NOW)).toEqual(NONE);
  });

  it('skips entries without the header form, and decides nothing after a cut read', () => {
    const odd: Listed[] = [
      { seq: 1, received: '2026-12-23T11:00:00.000Z', entry: null },
      { seq: 2, received: '2026-12-23T11:00:00.000Z', entry: 'proposal' },
      { seq: 3, received: '2026-12-23T11:00:00.000Z', entry: { boxes: {} } },
      entry(4, 'proposal', { not_after: '2026-12-24T11:00:00Z', request: 'X' }),
      entry(5, 'signature', { fingerprint: 'SHA256:' + 'A'.repeat(43), request: A }),
    ];
    expect(openRequestOf(odd, false, NOW)).toEqual(NONE);
    const found = openRequestOf([...odd, proposal(6, A)], false, NOW);
    expect(found.kind === 'open' && found.seq).toBe(6);
    expect(openRequestOf([proposal(1, A)], true, NOW)).toEqual({ kind: 'cut' });
    expect(openRequestOf([], true, NOW)).toEqual({ kind: 'cut' });
  });

  it('does not hide a fault that is not of the header form', () => {
    const broken = {
      seq: 1,
      received: '2026-12-23T11:00:00.000Z',
      entry: {
        get header(): never {
          throw new TypeError('boom');
        },
      },
    };
    expect(() => openRequestOf([broken], false, NOW)).toThrow('boom');
  });

  it('reads the mailbox once and names the approval page', async () => {
    const calls: string[] = [];
    const client = {
      request: async (method: string, path: string) => {
        calls.push(`${method} ${path}`);
        return { entries: [proposal(1, A)], more: false, next: 1 };
      },
    };
    expect(what(await loadOpenRequest({ client } as never, TARGET, NOW))).toBe(A);
    expect(calls).toEqual([`GET /v1/deploy-targets/${TARGET}/entries?after=0&limit=50`]);
    expect(approvalPath(TARGET, A)).toBe(`/deploy/${TARGET}/${A}`);
  });
});
