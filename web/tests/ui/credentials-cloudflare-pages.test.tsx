// U-WEB-credentials-cloudflare-pages: the settings section "Credentials" lists the Cloudflare Pages token (written by
// the agent tool's `credentials set-cloudflare-pages`, ADR-524) with its projects and released workgroups, never the
// token or the account, and offers to delete it like every record.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { credWorld, seed } from '../core/credentials/world';
import { mount } from './chat-world';

const BODY = {
  api_token: 'cloudflare-token-secret-ui',
  account_id: 'fedcba9876543210fedcba9876543210',
  projects: ['app-prd', 'app-stg'],
  use: { wgs: ['01930001-0000-7000-8000-0000000000aa'] },
};

describe('credentials list', () => {
  it('lists the Cloudflare Pages token with its projects, without the token or the account', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    t.client.on('GET /v1/me/credentials/cloudflare_pages', () => {
      const found = t.hub.records.get('cloudflare_pages');
      if (found === undefined) throw new HubError('not_found', 404);
      return { record: found.record };
    });
    await seed(t, 'cloudflare_pages', BODY);
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
    expect(await screen.findByTestId('credentials.item.cloudflare_pages.detail')).toHaveTextContent(
      'Projects app-prd, app-stg, released to 1 workgroup(s)',
    );
    expect(screen.getByTestId('credentials.item.cloudflare_pages')).toHaveTextContent('Cloudflare Pages token');
    expect(screen.getByTestId('credentials.item.cloudflare_pages.delete')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain('cloudflare-token-secret-ui');
    expect(document.body.innerHTML).not.toContain(BODY.account_id);
  });
});
