// U-WEB-credentials-kas: the KAS login of the mail provider (`subscriptions mailbox --from-kas` of the agent tool) is
// a credential kind of its own; the web checks its body exactly as contracts/credentials/kas.json allows, so it lists,
// rotates and deletes the record, and shows only the login, never the password.
import { describe, expect, it } from 'vitest';
import { isCredentialKind, summarize, validBody } from '../../../src/core/credentials/records';
import { KINDS } from '../../../src/core/crypto/credential';

const BODY = { login: 'w0000000', password: 'kas-password-secret' };

describe('the KAS login', () => {
  it('is a known kind', () => {
    expect(KINDS).toContain('kas');
    expect(isCredentialKind('kas')).toBe(true);
  });

  it('accepts exactly the body of the contract', () => {
    expect(validBody('kas', BODY)).toBe(true);
    expect(validBody('kas', { ...BODY, password: 'with space and ü' })).toBe(true);
    for (const broken of [
      { login: '' },
      { login: 'W0000000' },
      { login: 'w-0' },
      { login: 'w'.repeat(33) },
      { login: 7 },
      { password: '' },
      { password: 'x'.repeat(1025) },
      { password: 7 },
      { extra: 1 },
    ]) {
      expect(validBody('kas', { ...BODY, ...broken })).toBe(false);
    }
    expect(validBody('kas', { login: BODY.login })).toBe(false);
    expect(validBody('kas', 'x')).toBe(false);
  });

  it('is summarized without the password', () => {
    const shown = summarize('kas', BODY);
    expect(shown).toEqual({ kind: 'kas', login: 'w0000000' });
    expect(JSON.stringify(shown)).not.toContain('kas-password-secret');
  });
});
