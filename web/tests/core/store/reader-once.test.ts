// U-WEB-reader-once (KOR-35): the reader asks for the excluded platform devices of an org and whether it has a platform
// device at every event; both are answered once per (immutable) platform and org state, with the answers of
// `excludedFor` - a tab that pulls ten pages of events no longer walks every principal ten thousand times.
import { describe, expect, it } from 'vitest';
import { CryptoError } from '../../../src/core/crypto/errors';
import { type Certification, excludedFor, PlatformState } from '../../../src/core/log/platform';
import type { OrgState } from '../../../src/core/log/state';
import { excludedOnce, withPlatformDevice } from '../../../src/core/store/reader';

const cert = (device: string, seq: number, decertifiedSeq: number | null): Certification => ({
  device,
  kem: 'k',
  sig: 's',
  seq,
  inviteId: 'invite',
  decertifiedSeq,
});

function platform(certifications: Certification[]): PlatformState {
  return new PlatformState({
    root: 'r',
    seq: 10,
    head: 'h',
    invites: new Map(),
    certifications: new Map(certifications.map((item) => [item.seq, item])),
    devices: new Map(certifications.map((item) => [item.device, item.seq])),
    roles: new Map(),
    orgAccess: new Map(),
    userCertifications: new Map(),
    users: new Map(),
    userInvites: new Map(),
    policies: new Map(),
    operatorSubscriptions: new Map(),
    supportBound: new Map(),
  });
}

/** An org state as far as the questions read it: its principals (a frozen snapshot, like the real one). */
const org = (principals: { id: string; platformSeq: number | null }[]): OrgState =>
  Object.freeze({
    org: 'o',
    private: false,
    principals: new Map(principals.map((principal) => [principal.id, principal])),
  }) as unknown as OrgState;

describe('the excluded platform devices', () => {
  const state = platform([cert('dev-old', 1, 5), cert('dev-new', 6, null)]);
  const members = org([
    { id: 'dev-old', platformSeq: 1 },
    { id: 'dev-new', platformSeq: 6 },
    { id: 'user', platformSeq: null },
  ]);

  it('answers as excludedFor does, once per platform and org state', () => {
    const first = excludedOnce(state, members);
    expect(first).toEqual(excludedFor(state, members));
    expect(first).toEqual(['dev-old']);
    expect(excludedOnce(state, members)).toBe(first);
    expect(Object.isFrozen(first)).toBe(true);
    // a new state of either log is asked anew
    const later = platform([cert('dev-old', 1, 5), cert('dev-new', 6, 8)]);
    expect(excludedOnce(later, members)).toEqual(['dev-new', 'dev-old']);
    const grown = org([{ id: 'dev-old', platformSeq: 1 }]);
    expect(excludedOnce(state, grown)).not.toBe(first);
  });

  it('without a verified platform log: none for an org without platform devices, a refusal for one with them', () => {
    const plain = org([{ id: 'user', platformSeq: null }]);
    expect(excludedOnce(null, plain)).toEqual([]);
    expect(excludedOnce(null, plain)).toBe(excludedOnce(null, plain));
    expect(() => excludedOnce(null, members)).toThrow(CryptoError);
    // a refusal is not remembered: it is asked (and refused) again
    expect(() => excludedOnce(null, members)).toThrow(CryptoError);
  });

  it('knows once per org state whether it has a platform device', () => {
    expect(withPlatformDevice(members)).toBe(true);
    expect(withPlatformDevice(members)).toBe(true);
    expect(withPlatformDevice(org([{ id: 'user', platformSeq: null }]))).toBe(false);
  });
});
