// The rule of a second try after a refused write (`replaced.ts`): it goes on only over a demonstrated continuation of
// the login that was read first, for every kind of subscription alike. Every address and account is invented.
import { describe, expect, it } from 'vitest';
import {
  checkContinues,
  continues,
  hasSignature,
  type Held,
  heldOf,
  signedAt,
} from '../../../src/core/subscriptions/replaced';
import { SUBSCRIPTION_KINDS } from '../../../src/core/subscriptions/kinds';
import { pastedToken } from '../credentials/manage-hub';

describe.each([...SUBSCRIPTION_KINDS])('a %s read again', (kind) => {
  const before: Held = { kind, version: 3, sig: 'one', email: 'seat@example.com', account: null, login: 'x' };

  it.each([
    ['the very record', {}, true],
    ['a later version of the same login', { version: 4, sig: 'two' }, true],
    ['a later version of the account', { version: 4, sig: 'two', login: 'y' }, true],
    ['a later version that names the account as well', { version: 5, sig: 'two', login: 'y', account: 'a' }, true],
    ['the same version with another signature', { sig: 'two' }, false],
    ['a lower version', { version: 2, sig: 'two' }, false],
    ['a lower version with the same signature', { version: 2 }, false],
    ['a later version of another address', { version: 4, sig: 'two', login: 'y', email: 'other@example.com' }, false],
    ['a later version without an address', { version: 4, sig: 'two', login: 'y', email: null }, false],
    ['a later version of another kind', { version: 4, sig: 'two', kind: 'mailbox' }, false],
  ] as const)('%s', (_what, changed, expected) => {
    const now = { ...before, ...changed };
    expect(continues(before, now)).toBe(expected);
    if (expected) expect(() => checkContinues(before, now)).not.toThrow();
    else expect(() => checkContinues(before, now)).toThrow('subscription_replaced');
  });

  it('continues no login of another account with the same address, and without an address the same login alone', () => {
    const later = { ...before, version: 4, sig: 'two', login: 'y' };
    expect(continues({ ...before, account: 'a' }, { ...later, account: 'b' })).toBe(false);
    expect(continues({ ...before, email: null }, { ...later, email: null })).toBe(false);
    expect(continues({ ...before, email: null }, { ...later, login: 'x', email: null })).toBe(true);
    // a record that names neither a token nor an address shows nothing
    const nobody = { ...before, login: null, email: null };
    expect(continues(nobody, { ...nobody, version: 4, sig: 'two' })).toBe(false);
  });

  it('is held by the address and the account its body names and a digest of its login', async () => {
    const read = { kind, version: 1, sig: 'one' };
    const seat = { token: 'token-not-real', email: 'Seat@Example.com' };
    const held = await heldOf(read, seat);
    expect(held).toEqual({ ...read, email: 'seat@example.com', account: null, login: held.login });
    expect(held.login).toMatch(/^[0-9a-f]{64}$/);
    // the owner's words and the order of the fields are no part of the login, every other field is
    const words = { name: 'Seat', note: 'n', use: { pool: true, orgs: [] }, mailbox: {} };
    const loginOf = async (body: Record<string, unknown>) => (await heldOf(read, body)).login;
    expect(await loginOf({ ...words, email: seat.email, token: seat.token })).toBe(held.login);
    expect(await loginOf({ ...seat, token: 'another-not-real' })).not.toBe(held.login);
    expect(await loginOf({ relogin: 'logged_out', ...words })).toBeNull();
    expect((await heldOf(read, { token: 'token-not-real', account_id: 'acc-1' })).account).toBe('acc-1');
    const token = pastedToken('seat@example.com', 'acc-2');
    expect((await heldOf(read, { token, email: 'seat@example.com' })).account).toBe('acc-2');
  });
});

describe('the time a new version is signed at', () => {
  const [earlier, own, later] = ['2026-12-29T09:00:00.000Z', '2026-12-29T10:00:00.000Z', '2026-12-29T11:00:00.001Z'];
  const now = Date.parse(own);

  it.each([...SUBSCRIPTION_KINDS])('is the own one, and never before the version it replaces (%s)', (kind) => {
    expect(signedAt(kind, now, earlier)).toBe(own);
    expect(signedAt(kind, now, own)).toBe(own);
    expect(signedAt(kind, now, later)).toBe(later);
    expect(signedAt(kind, now, null)).toBe(own);
    expect(() => signedAt(kind, now, 'yesterday')).toThrow();
  });

  it('is the own one for a record of another kind', () => {
    for (const kind of ['github', 'mailbox', 'openai_api_key']) expect(signedAt(kind, now, later)).toBe(own);
  });
});

describe('the signature of a stored record', () => {
  it('is 64 bytes in base64url, else the hub has nothing to compare', () => {
    expect(hasSignature({ sig: 'A'.repeat(86) })).toBe(true);
    for (const sig of [undefined, null, 7, '', 'AAAA', 'A'.repeat(85), `${'A'.repeat(85)}+`])
      expect(hasSignature({ sig })).toBe(false);
    for (const record of [null, undefined, 'x', {}]) expect(hasSignature(record)).toBe(false);
  });
});
