// The rule of a second try after a refused write (`replaced.ts`): it goes on only over a demonstrated continuation of
// the login that was read first, for every kind of subscription alike. Every address and account is invented.
import { describe, expect, it } from 'vitest';
import { checkContinues, continues, hasSignature, type Held, heldOf } from '../../../src/core/subscriptions/replaced';
import { SUBSCRIPTION_KINDS } from '../../../src/core/subscriptions/kinds';
import { pastedToken } from '../credentials/manage-hub';

describe.each([...SUBSCRIPTION_KINDS])('a %s read again', (kind) => {
  const before: Held = { kind, version: 3, sig: 'one', email: 'seat@example.com', account: null };

  it.each([
    ['the very record', {}, true],
    ['a later version of the account', { version: 4, sig: 'two' }, true],
    ['a later version that names the account as well', { version: 5, sig: 'two', account: 'a' }, true],
    ['the same version with another signature', { sig: 'two' }, false],
    ['a lower version', { version: 2, sig: 'two' }, false],
    ['a lower version with the same signature', { version: 2 }, false],
    ['a later version of another address', { version: 4, sig: 'two', email: 'other@example.com' }, false],
    ['a later version without an address', { version: 4, sig: 'two', email: null }, false],
    ['a later version of another kind', { version: 4, sig: 'two', kind: 'mailbox' }, false],
  ] as const)('%s', (_what, changed, expected) => {
    const now = { ...before, ...changed };
    expect(continues(before, now)).toBe(expected);
    if (expected) expect(() => checkContinues(before, now)).not.toThrow();
    else expect(() => checkContinues(before, now)).toThrow('subscription_replaced');
  });

  it('continues no login of another account with the same address, and none without an address', () => {
    const later = { ...before, version: 4, sig: 'two' };
    expect(continues({ ...before, account: 'a' }, { ...later, account: 'b' })).toBe(false);
    expect(continues({ ...before, email: null }, { ...later, email: null })).toBe(false);
  });

  it('is held by its address in lower case and the account its login names', () => {
    const read = { kind, version: 1, sig: 'one' };
    expect(heldOf(read, {}, 'Seat@Example.com')).toEqual({ ...read, email: 'seat@example.com', account: null });
    expect(heldOf(read, { account_id: 'acc-1' }, null)).toEqual({ ...read, email: null, account: 'acc-1' });
    const token = pastedToken('seat@example.com', 'acc-2');
    expect(heldOf(read, { token }, 'seat@example.com').account).toBe('acc-2');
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
