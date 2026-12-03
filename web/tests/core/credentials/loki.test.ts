// U-WEB-credentials-loki (ADR-440 section 2): the login of the log store (Loki, `credentials set-loki` of the agent
// tool) is a credential kind of its own; the web checks its body exactly as contracts/credentials/loki.json allows, so
// it lists, stores, rotates and deletes the record, and shows only URL, user and release, never the password.
import { describe, expect, it } from 'vitest';
import { isCredentialKind, listCredentials, summarize, validBody } from '../../../src/core/credentials/records';
import { KINDS } from '../../../src/core/crypto/credential';
import { credWorld } from './world';

const WG = '01930001-0000-7000-8000-0000000000aa';
const BODY = { url: 'https://logs.example.com', user: 'someone-platform', password: 'loki-password-secret' };

describe('the log store login', () => {
  it('is a known kind', () => {
    expect(KINDS).toContain('loki');
    expect(isCredentialKind('loki')).toBe(true);
  });

  it('accepts exactly the body of the contract', () => {
    expect(validBody('loki', BODY)).toBe(true);
    expect(validBody('loki', { ...BODY, use: { wgs: [WG] } })).toBe(true);
    expect(validBody('loki', { ...BODY, use: { wgs: [] } })).toBe(true);
    expect(validBody('loki', { ...BODY, url: 'https://logs.example.com:3100/loki-x/a.b' })).toBe(true);
    expect(validBody('loki', { ...BODY, password: 'with space ~' })).toBe(true);
    for (const broken of [
      { url: 'http://logs.example.com' },
      { url: 'https://logs.example.com/' },
      { url: 7 },
      { user: '' },
      { user: 'a b' },
      { user: 'u'.repeat(65) },
      { user: 7 },
      { password: '' },
      { password: 'ü' },
      { password: 'x'.repeat(257) },
      { password: 7 },
      { use: { wgs: ['not-a-uuid'] } },
      { use: { wgs: [WG, WG] } },
      { use: { wgs: [WG], extra: 1 } },
      { use: [] },
      { extra: 1 },
    ]) {
      expect(validBody('loki', { ...BODY, ...broken })).toBe(false);
    }
    expect(validBody('loki', { url: BODY.url, user: BODY.user })).toBe(false);
    expect(validBody('loki', 'x')).toBe(false);
  });

  it('is summarized without the password', () => {
    const shown = summarize('loki', BODY);
    expect(shown).toEqual({ kind: 'loki', url: BODY.url, user: BODY.user, wgs: [] });
    expect(JSON.stringify(shown)).not.toContain('loki-password-secret');
    const released = summarize('loki', { ...BODY, use: { wgs: [WG] } });
    expect(released).toEqual({ kind: 'loki', url: BODY.url, user: BODY.user, wgs: [WG] });
    expect(JSON.stringify(released)).not.toContain('loki-password-secret');
  });

  it('is listed with the other records', async () => {
    const t = await credWorld();
    const TS = '2026-12-02T10:00:00.000Z';
    t.client.on('GET /v1/me/credentials', () => ({
      credentials: [
        { kind: 'loki', version: 1, epoch: 1, updated_at: TS },
        { kind: 'github', version: 2, epoch: 1, updated_at: TS },
      ],
    }));
    expect(await listCredentials(t.context)).toEqual([
      { kind: 'github', version: 2, epoch: 1, updatedAt: TS },
      { kind: 'loki', version: 1, epoch: 1, updatedAt: TS },
    ]);
  });
});
