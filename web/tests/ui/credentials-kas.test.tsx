// U-WEB-credentials-kas: the settings section "Credentials" lists the KAS login of the mail provider (written by the
// agent tool's `credentials set-kas`) with its login, never the password, and offers to delete it like every record.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { credWorld, seed } from '../core/credentials/world';
import { mount } from './chat-world';

const BODY = { login: 'w0000000', password: 'kas-password-secret-ui' };

describe('credentials list', () => {
  it('lists the KAS login without its password', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    t.client.on('GET /v1/me/credentials/kas', () => {
      const found = t.hub.records.get('kas');
      if (found === undefined) throw new HubError('not_found', 404);
      return { record: found.record };
    });
    await seed(t, 'kas', BODY);
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
    expect(await screen.findByTestId('credentials.item.kas.detail')).toHaveTextContent(
      'Login w0000000 (the agent tool takes subscription mailboxes over with it)',
    );
    expect(screen.getByTestId('credentials.item.kas')).toHaveTextContent('KAS login of the mail provider');
    expect(screen.getByTestId('credentials.item.kas.delete')).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain('kas-password-secret-ui');
  });
});
