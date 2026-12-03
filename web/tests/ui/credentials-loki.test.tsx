// U-WEB-credentials-loki (ADR-440 section 2): the settings section "Credentials" lists the log store login (written by
// the agent tool's `credentials set-loki`) with its user, URL and number of released workgroups, never the password,
// and offers to delete it like every record.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { credWorld, seed } from '../core/credentials/world';
import { mount } from './chat-world';

const BODY = {
  url: 'https://logs.example.com',
  user: 'someone-platform',
  password: 'loki-password-secret-ui',
  use: { wgs: ['01930001-0000-7000-8000-0000000000aa'] },
};

describe('credentials list', () => {
  it('lists the log store login without its password (ADR-440)', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    t.client.on('GET /v1/me/credentials/loki', () => {
      const found = t.hub.records.get('loki');
      if (found === undefined) throw new HubError('not_found', 404);
      return { record: found.record };
    });
    await seed(t, 'loki', BODY);
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
    expect(await screen.findByTestId('credentials.item.loki.detail')).toHaveTextContent(
      'User someone-platform at https://logs.example.com, released to 1 workgroup(s)',
    );
    expect(screen.getByTestId('credentials.item.loki')).toHaveTextContent('Production logs login (Loki)');
    expect(screen.getByTestId('credentials.item.loki')).toHaveAttribute('data-status', 'verified');
    expect(screen.getByTestId('credentials.item.loki.delete')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain('loki-password-secret-ui');
  });
});
