// U-WEB-credentials-cloudflare-pages: the Cloudflare Pages token (ADR-524, `credentials set-cloudflare-pages` of the
// agent tool) is a credential kind of its own; the web checks its body exactly as
// contracts/credentials/cloudflare_pages.json allows, so it lists, rotates and deletes the record, and shows only the
// projects and the number of workgroups, never the token or the account.
import { describe, expect, it } from 'vitest';
import { isCredentialKind, summarize, validBody } from '../../../src/core/credentials/records';
import { KINDS } from '../../../src/core/crypto/credential';

const WG = '01930001-0000-7000-8000-0000000000aa';
const BODY = {
  api_token: 'cloudflare-token-secret',
  account_id: 'fedcba9876543210fedcba9876543210',
  projects: ['app-prd', 'app-stg'],
};

describe('the Cloudflare Pages token', () => {
  it('is a known kind', () => {
    expect(KINDS).toContain('cloudflare_pages');
    expect(isCredentialKind('cloudflare_pages')).toBe(true);
  });

  it('accepts exactly the body of the contract', () => {
    expect(validBody('cloudflare_pages', BODY)).toBe(true);
    expect(validBody('cloudflare_pages', { ...BODY, use: { wgs: [WG] } })).toBe(true);
    for (const broken of [
      { api_token: '' },
      { api_token: 'with space' },
      { api_token: 7 },
      { account_id: 'FEDCBA9876543210FEDCBA9876543210' },
      { account_id: 'fedcba' },
      { projects: [] },
      { projects: ['app', 'app'] },
      { projects: ['App'] },
      { projects: 'app' },
      { projects: Array.from({ length: 51 }, (_, index) => `app-${index}`) },
      { use: { wgs: [WG, WG] } },
      { use: { wgs: ['no-uuid'] } },
      { zone: 'x' },
    ]) {
      expect(validBody('cloudflare_pages', { ...BODY, ...broken })).toBe(false);
    }
    expect(validBody('cloudflare_pages', { api_token: BODY.api_token, account_id: BODY.account_id })).toBe(false);
    expect(validBody('cloudflare_pages', 'x')).toBe(false);
  });

  it('is summarized without the token and the account', () => {
    expect(summarize('cloudflare_pages', BODY)).toEqual({
      kind: 'cloudflare_pages',
      projects: ['app-prd', 'app-stg'],
      wgs: [],
    });
    const released = summarize('cloudflare_pages', { ...BODY, use: { wgs: [WG] } });
    expect(released).toEqual({ kind: 'cloudflare_pages', projects: ['app-prd', 'app-stg'], wgs: [WG] });
    expect(JSON.stringify(released)).not.toContain('cloudflare-token-secret');
    expect(JSON.stringify(released)).not.toContain(BODY.account_id);
  });
});
