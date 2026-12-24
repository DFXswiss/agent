// U-WEB-credentials-kas: the KAS login of the mail provider (`subscriptions mailbox --from-kas` of the agent tool) is
// a credential kind of its own; the web checks its body exactly as contracts/credentials/kas.json allows, so it lists,
// rotates and deletes the record, and shows only the login, never the password.
import { describe, expect, it } from 'vitest';
import { isCredentialKind, summarize, validBody } from '../../../src/core/credentials/records';
import { KINDS } from '../../../src/core/crypto/credential';

const BODY = { login: 'w0000000', password: 'kas-password-secret' };
const FIXTURES: Record<string, unknown> = import.meta.glob('../../../../contracts/fixtures/credentials/kas/*/*.json', {
  eager: true,
  import: 'default',
});
const TAKEOVER = { by: '0190f000-0000-7000-8000-0000000000a1', run: '0190f000-0000-7000-8000-0000000000a2' };

describe('the KAS login', () => {
  it('agrees with every fixture of the contract, as the agent tool does', () => {
    const fixtures = Object.entries(FIXTURES);
    expect(fixtures.map(([path]) => path.replace(/^.*\//, ''))).toEqual(
      expect.arrayContaining([
        'takeover-leap-day.json',
        'takeover-leap-day-of-a-century.json',
        'takeover-february-30.json',
        'takeover-april-31.json',
        'takeover-leap-day-of-no-leap-year.json',
        'takeover-year-zero.json',
      ]),
    );
    for (const [path, instance] of fixtures) {
      expect(validBody('kas', instance), path).toBe(path.includes('/valid/'));
    }
  });

  it("takes a reservation's end only on a real calendar date", () => {
    for (const until of ['2028-02-29T00:00:00.000Z', '2000-02-29T23:59:59.999Z', '2026-12-31T23:59:59.999Z']) {
      expect(validBody('kas', { ...BODY, takeover: { ...TAKEOVER, until } }), until).toBe(true);
    }
    for (const until of [
      '2026-02-30T12:00:00.000Z',
      '2026-02-29T12:00:00.000Z',
      '2100-02-29T12:00:00.000Z',
      '2026-04-31T12:00:00.000Z',
      '2026-13-01T12:00:00.000Z',
      '2026-12-23T24:00:00.000Z',
      '0000-01-01T00:00:00.000Z',
      '2026-12-23T12:00:00Z',
    ]) {
      expect(validBody('kas', { ...BODY, takeover: { ...TAKEOVER, until } }), until).toBe(false);
    }
  });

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
